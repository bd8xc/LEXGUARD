"""In-memory metrics for benchmark observations."""

from bisect import bisect_left
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from math import isfinite
from statistics import median

from .schema import Observation, _require_duration, _require_identifier


_INPUT_LENGTH_LIMITS = (1_000, 5_000, 20_000, 50_000)
_CLAUSE_COUNT_LIMITS = (5, 10, 25, 50)
_MIN_COMPLETION_RATE = 1.0


def _interpolate(ordered: Sequence[float], q: float) -> float | None:
    if not ordered:
        return None
    rank = (len(ordered) - 1) * q / 100
    lower = int(rank)
    weight = rank - lower
    if not weight:
        return float(ordered[lower])
    return (1 - weight) * ordered[lower] + weight * ordered[lower + 1]


def percentile(values: Sequence[float], q: float) -> float | None:
    """Return the linearly interpolated percentile on a 0–100 scale."""
    if not 0 <= q <= 100:
        raise ValueError("percentile must be between 0 and 100")
    return _interpolate(sorted(values), q)


def _ratio(numerator: int | float, denominator: int | float) -> float | None:
    return numerator / denominator if denominator else None


def _is_timing_sample(row: Observation) -> bool:
    return row.completed and not row.warmup


def _metrics(observations: Sequence[Observation]) -> dict:
    totals = []
    input_chars = clause_count = 0
    clause_times = []
    stages = defaultdict(list)
    statuses = Counter()
    unavailable = Counter()
    failures = Counter()

    for row in observations:
        for agent, status in row.agent_statuses.items():
            statuses[agent] += 1
            if status == "unavailable":
                unavailable[agent] += 1
        if not row.completed:
            failures[row.failure_category or "unknown"] += 1
        if not _is_timing_sample(row):
            continue

        # Completed observations always have a duration under the schema.
        totals.append(row.total_ms)
        input_chars += row.input_chars
        if row.clause_count is not None:
            clause_count += row.clause_count
            clause_times.append(row.total_ms)
        for stage, duration in row.stage_ms.items():
            # The stage dictionary can be edited after Observation validation.
            try:
                _require_identifier(stage, "stage_ms stage name")
                _require_duration(duration, "stage_ms")
            except ValueError:
                continue
            stages[stage].append(duration)

    failed = sum(failures.values())
    completed = len(observations) - failed
    elapsed_ms = sum(totals)
    totals.sort()
    return {
        "attempted": len(observations),
        "completed": completed,
        "failed": failed,
        "timing_samples": len(totals),
        "failure_counts": dict(sorted(failures.items())),
        "completion_rate": _ratio(completed, len(observations)),
        "unavailable_agent_rate": _ratio(sum(unavailable.values()), sum(statuses.values())),
        "unavailable_agent_rates": {
            agent: unavailable[agent] / statuses[agent] for agent in sorted(statuses)
        },
        "total_ms": {
            "median": _interpolate(totals, 50),
            "p90": _interpolate(totals, 90),
            "p95": _interpolate(totals, 95),
            "min": totals[0] if totals else None,
            "max": totals[-1] if totals else None,
        },
        "chars_per_second": _ratio(input_chars * 1_000, elapsed_ms),
        "clauses_per_second": _ratio(clause_count * 1_000, sum(clause_times)),
        "cases_per_minute": _ratio(len(totals) * 60_000, elapsed_ms),
        "stage_median_ms": {stage: median(stages[stage]) for stage in sorted(stages)},
        "stage_sample_counts": {stage: len(stages[stage]) for stage in sorted(stages)},
    }


def _bands(
    rows: Sequence[Observation],
    limits: tuple[int, ...],
    size: Callable[[Observation], int | None],
    *,
    timed_bounds: bool = False,
) -> list[dict]:
    groups = defaultdict(list)
    for row in rows:
        value = size(row)
        if value is not None:
            groups[bisect_left(limits, value)].append((value, row))

    bands = []
    for index, group in sorted(groups.items()):
        samples = group
        if timed_bounds:
            samples = [(value, row) for value, row in group if _is_timing_sample(row)]
        bands.append(
            {
                "lower_bound": limits[index - 1] + 1 if index else 0,
                "upper_bound": limits[index] if index < len(limits) else None,
                "observed_min": min((value for value, _ in samples), default=None),
                "observed_max": max((value for value, _ in samples), default=None),
                "case_ids": sorted({row.case_id for _, row in samples}),
                "metrics": _metrics([row for _, row in group]),
            },
        )
    return bands


def _profiles(observations: Sequence[Observation]) -> dict[str, list[Observation]]:
    profiles = defaultdict(list)
    for row in observations:
        profiles[row.profile].append(row)
    return profiles


def summarize(observations: Sequence[Observation]) -> dict[str, object]:
    """Summarize each profile with case and size-band breakdowns.

    Supply observations in execution order within each profile and run ID.
    The first attempt in each batch belongs to the cold group. Later
    attempts belong to the warm group. The measured view pools both groups.

    Reliability includes warm-up attempts. Timing and throughput use only
    completed non-warm-up attempts. Clause throughput further requires a
    known clause count, including zero.
    """
    profiles = {}
    for profile, rows in sorted(_profiles(observations).items()):
        seen_runs = set()
        cold, warm = [], []
        cases = defaultdict(list)
        for row in rows:
            if row.run_id not in seen_runs:
                cold.append(row)
                seen_runs.add(row.run_id)
            else:
                warm.append(row)
            cases[row.case_id].append(row)

        profiles[profile] = {
            "warmup_count": sum(row.warmup for row in rows),
            "measured": _metrics(rows),
            "cold": _metrics(cold),
            "warm": _metrics(warm),
            "cases": {case_id: _metrics(group) for case_id, group in sorted(cases.items())},
            "input_length_bands": _bands(rows, _INPUT_LENGTH_LIMITS, lambda row: row.input_chars),
            "clause_count_bands": _bands(rows, _CLAUSE_COUNT_LIMITS, lambda row: row.clause_count),
        }
    return {"profiles": profiles}


def working_range(
    observations: Sequence[Observation], max_p95_ms: float | None = None
) -> dict[str, object]:
    """Pick each profile's largest observed character band with 100% completion.

    Completion includes all attempts. The p95, observed bounds and case IDs
    use completed non-warm-up attempts. Each qualifying band must have a
    p95 at or below the supplied limit, when set.
    """
    if max_p95_ms is not None and (not isfinite(max_p95_ms) or max_p95_ms < 0):
        raise ValueError("max_p95_ms must be finite and non-negative")

    profiles = {}
    for profile, rows in sorted(_profiles(observations).items()):
        bands = _bands(rows, _INPUT_LENGTH_LIMITS, lambda row: row.input_chars, timed_bounds=True)
        chosen = None
        for band in reversed(bands):
            metrics = band["metrics"]
            p95 = metrics["total_ms"]["p95"]
            if (
                metrics["completion_rate"] >= _MIN_COMPLETION_RATE
                and p95 is not None
                and (max_p95_ms is None or p95 <= max_p95_ms)
            ):
                chosen = band
                break
        profiles[profile] = {"status": "ok" if chosen else "insufficient_data", "band": chosen}

    return {
        "status": "ok" if any(result["band"] is not None for result in profiles.values()) else "insufficient_data",
        "min_completion_rate": _MIN_COMPLETION_RATE,
        "max_p95_ms": max_p95_ms,
        "profiles": profiles,
    }
