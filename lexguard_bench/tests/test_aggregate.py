import json
from dataclasses import replace

import pytest

from lexguard_bench.aggregate import percentile, summarize, working_range
from lexguard_bench.schema import Observation


def observation(**changes):
    return replace(
        Observation(
            run_id="batch-1",
            profile="cpu",
            case_id="alpha",
            warmup=False,
            completed=True,
            total_ms=1000,
            input_chars=1000,
            clause_count=5,
            stage_ms={"cr": 200, "rag": 30},
            agent_statuses={"cr": "complete", "le": "skipped"},
            failure_category=None,
        ),
        **changes,
    )


@pytest.mark.parametrize(
    ("values", "q", "expected"),
    [
        ([], 95, None),
        ([8], 95, 8.0),
        ([40, 10, 30, 20], 0, 10.0),
        ([40, 10, 30, 20], 50, 25.0),
        ([40, 10, 30, 20], 90, 37.0),
        ([40, 10, 30, 20], 95, 38.5),
        ([40, 10, 30, 20], 100, 40.0),
    ],
)
def test_percentile(values, q, expected):
    original = values[:]
    assert percentile(values, q) == expected
    assert values == original


@pytest.mark.parametrize("q", [-1, 101, float("nan")])
def test_percentile_rejects_out_of_range_quantiles(q):
    with pytest.raises(ValueError, match="percentile"):
        percentile([1], q)


def test_empty_input():
    assert summarize([]) == {"profiles": {}}
    result = working_range([])
    assert result["status"] == "insufficient_data"
    assert result["profiles"] == {}


def test_failed_runs_and_warmups_are_excluded_from_timing_but_visible():
    rows = [
        observation(warmup=True, total_ms=30_000, agent_statuses={"cr": "unavailable"}),
        observation(),
        observation(total_ms=3000, clause_count=None, stage_ms={"cr": 400, "cl": 0}),
        observation(
            completed=False, total_ms=9000, clause_count=50, stage_ms={"cr": 8000},
            agent_statuses={"cr": "unavailable"}, failure_category="timeout",
        ),
    ]
    profile = summarize(rows)["profiles"]["cpu"]
    measured = profile["measured"]
    assert profile["warmup_count"] == 1
    assert (measured["attempted"], measured["completed"], measured["failed"]) == (4, 3, 1)
    assert measured["completion_rate"] == pytest.approx(3 / 4)
    assert measured["timing_samples"] == 2
    assert measured["failure_counts"] == {"timeout": 1}
    assert measured["unavailable_agent_rate"] == pytest.approx(2 / 6)
    assert measured["unavailable_agent_rates"] == {"cr": pytest.approx(2 / 4), "le": 0}
    assert measured["total_ms"] == {
        "median": 2000, "p90": 2800, "p95": 2900, "min": 1000, "max": 3000,
    }
    assert measured["chars_per_second"] == 500
    assert measured["clauses_per_second"] == 5
    assert measured["cases_per_minute"] == 30
    assert measured["stage_median_ms"] == {"cl": 0, "cr": 300, "rag": 30}
    assert measured["stage_sample_counts"] == {"cl": 1, "cr": 2, "rag": 1}
    cold = profile["cold"]
    assert cold["completion_rate"] == 1
    assert cold["timing_samples"] == 0
    assert all(value is None for value in cold["total_ms"].values())
    assert all(cold[key] is None for key in ("chars_per_second", "clauses_per_second", "cases_per_minute"))
    assert cold["stage_median_ms"] == {}
    assert profile["warm"]["attempted"] == 3
    assert profile["warm"]["total_ms"] == measured["total_ms"]


def test_profile_case_and_band_comparisons_retain_equal_size_cases():
    rows = [
        observation(),
        observation(total_ms=3000),
        observation(case_id="beta", total_ms=5000),
        observation(case_id="gamma", input_chars=1001, clause_count=6),
        observation(profile="gpu", total_ms=200),
    ]
    profiles = summarize(rows)["profiles"]
    assert set(profiles) == {"cpu", "gpu"}
    cpu = profiles["cpu"]
    assert cpu["cases"]["alpha"]["total_ms"]["median"] == 2000
    assert cpu["cases"]["beta"]["total_ms"]["median"] == 5000
    assert profiles["gpu"]["cases"]["alpha"]["total_ms"]["median"] == 200
    for key, upper, next_upper in [("input_length_bands", 1000, 5000), ("clause_count_bands", 5, 10)]:
        first, second = cpu[key]
        assert first["upper_bound"] == upper
        assert first["case_ids"] == ["alpha", "beta"]
        assert first["metrics"]["total_ms"]["median"] == 3000
        assert second["upper_bound"] == next_upper
        assert second["case_ids"] == ["gamma"]
        assert profiles["gpu"][key][0]["metrics"]["total_ms"]["median"] == 200


def test_cold_is_first_observation_for_each_ordered_profile_batch():
    rows = [
        observation(warmup=True, total_ms=8000),
        observation(run_id="batch-2", total_ms=2000),
        observation(warmup=True, total_ms=7000),
        observation(profile="gpu", total_ms=100),
        observation(total_ms=3000),
        observation(run_id="batch-2", total_ms=4000),
    ]
    profiles = summarize(rows)["profiles"]
    cold = profiles["cpu"]["cold"]
    assert cold["attempted"] == 2
    assert cold["timing_samples"] == 1
    assert cold["total_ms"]["median"] == 2000
    assert (cold["chars_per_second"], cold["clauses_per_second"], cold["cases_per_minute"]) == (
        500, 2.5, 30,
    )
    assert profiles["cpu"]["warm"]["total_ms"]["median"] == 3500
    assert profiles["cpu"]["warm"]["attempted"] == 3
    assert profiles["cpu"]["measured"]["attempted"] == 5
    assert profiles["gpu"]["cold"]["attempted"] == 1
    assert profiles["gpu"]["warm"]["attempted"] == 0


def test_missing_measurements_and_zero_elapsed_time_produce_json_nulls():
    rows = [
        observation(profile="warmup-only", warmup=True),
        observation(profile="failed", completed=False, total_ms=None, clause_count=None),
        observation(profile="zero", total_ms=0, clause_count=0, stage_ms={}, agent_statuses={}),
    ]
    summary = summarize(rows)
    json.dumps(summary, allow_nan=False)
    profiles = summary["profiles"]
    assert profiles["warmup-only"]["measured"]["completion_rate"] == 1
    assert profiles["warmup-only"]["measured"]["total_ms"]["p95"] is None
    assert profiles["failed"]["measured"]["completion_rate"] == 0
    assert profiles["failed"]["measured"]["failure_counts"] == {"unknown": 1}
    assert profiles["failed"]["measured"]["total_ms"]["p95"] is None
    assert profiles["failed"]["clause_count_bands"] == []
    zero = profiles["zero"]["measured"]
    assert zero["total_ms"]["p95"] == 0
    assert zero["unavailable_agent_rate"] is None
    assert all(zero[key] is None for key in ("chars_per_second", "clauses_per_second", "cases_per_minute"))


def test_working_range_selects_largest_eligible_band_per_profile():
    rows = [
        observation(),
        observation(input_chars=3000, total_ms=1500),
        observation(input_chars=2500, total_ms=1500),
        observation(input_chars=5000, warmup=True, total_ms=10_000),
        observation(input_chars=6000, total_ms=1000),
        observation(input_chars=7000, completed=False, total_ms=None),
        observation(input_chars=51_000, total_ms=4000),
        observation(profile="gpu", input_chars=6000, total_ms=400),
        observation(profile="groq", completed=False, total_ms=None),
    ]
    result = working_range(rows, max_p95_ms=1500)
    assert result["status"] == "ok"
    profiles = result["profiles"]
    assert profiles["cpu"]["band"]["upper_bound"] == 5000
    assert profiles["cpu"]["band"]["observed_max"] == 3000
    assert profiles["cpu"]["band"]["metrics"]["total_ms"]["p95"] == 1500
    assert profiles["gpu"]["band"]["upper_bound"] == 20_000
    assert profiles["groq"] == {"status": "insufficient_data", "band": None}
    assert working_range(rows)["profiles"]["cpu"]["band"]["upper_bound"] is None
    assert working_range(rows, max_p95_ms=399)["status"] == "insufficient_data"


def test_working_range_bounds_and_case_ids_use_only_timed_samples():
    rows = [
        observation(case_id="warmup-low", input_chars=1100, warmup=True, total_ms=8000),
        observation(case_id="warmup-high", input_chars=4900, warmup=True, total_ms=9000),
        observation(case_id="alpha", input_chars=2500),
        observation(case_id="beta", input_chars=3000),
        observation(case_id="alpha", input_chars=2500),
    ]
    band = working_range(rows, max_p95_ms=1000)["profiles"]["cpu"]["band"]
    assert (band["lower_bound"], band["upper_bound"]) == (1001, 5000)
    assert (band["observed_min"], band["observed_max"]) == (2500, 3000)
    assert band["case_ids"] == ["alpha", "beta"]
    assert band["metrics"]["attempted"] == band["metrics"]["completed"] == 5
    assert band["metrics"]["timing_samples"] == 3


def test_later_failed_warmup_counts_in_reliability_and_working_range():
    rows = [
        observation(warmup=True, total_ms=8000),
        observation(
            warmup=True, completed=False, total_ms=9000, failure_category="timeout",
            agent_statuses={"cr": "unavailable"}, stage_ms={"cr": 8000},
        ),
        observation(),
    ]
    profile = summarize(rows)["profiles"]["cpu"]
    assert profile["warmup_count"] == 2
    for metrics, attempted in (
        (profile["measured"], 3),
        (profile["warm"], 2),
        (profile["cases"]["alpha"], 3),
        (profile["input_length_bands"][0]["metrics"], 3),
        (profile["clause_count_bands"][0]["metrics"], 3),
    ):
        assert metrics["attempted"] == attempted
        assert metrics["failed"] == 1
        assert metrics["completion_rate"] == (attempted - 1) / attempted
        assert metrics["failure_counts"] == {"timeout": 1}
        assert metrics["unavailable_agent_rates"]["cr"] == 1 / attempted
        assert metrics["total_ms"]["p95"] == 1000
        assert metrics["stage_median_ms"]["cr"] == 200
    assert working_range(rows)["profiles"]["cpu"] == {"status": "insufficient_data", "band": None}
    assert working_range(rows[:1])["status"] == "insufficient_data"


@pytest.mark.parametrize(
    ("stage", "duration"),
    [("stage.sk-proj-fakevalue", 11), ("invalid label", 12), (13, 13), ("bad-duration", float("nan"))],
)
def test_mutated_stage_labels_and_durations_are_filtered_at_aggregation(stage, duration):
    row = observation(stage_ms={"server.custom-stage_v2": 42})
    row.stage_ms[stage] = duration
    profile = summarize([row])["profiles"]["cpu"]
    metrics = working_range([row])["profiles"]["cpu"]["band"]["metrics"]
    for output in (profile["measured"], profile["cold"], profile["cases"]["alpha"], metrics):
        assert output["stage_median_ms"] == {"server.custom-stage_v2": 42}
        assert output["stage_sample_counts"] == {"server.custom-stage_v2": 1}
    json.dumps(profile, allow_nan=False)
    assert row.stage_ms.keys() == {"server.custom-stage_v2", stage}


@pytest.mark.parametrize("limit", [-1, float("inf"), float("nan")])
def test_working_range_rejects_invalid_p95_limits(limit):
    with pytest.raises(ValueError, match="max_p95_ms"):
        working_range([], max_p95_ms=limit)
