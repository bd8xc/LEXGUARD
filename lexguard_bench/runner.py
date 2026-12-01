"""Run one external benchmark batch and export portable observations."""

import csv
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .http_client import BenchmarkHTTPError, _deadline, _remaining, replay_progress, submit_text, wait_for_job
from .schema import BenchmarkProfile, CorpusCase, Observation, sanitize_api_host


_AGENTS = ("cr", "cl", "coi", "le")
_PRIMARY_STAGES = {"extract", "segment", "report", *_AGENTS}
_STAGES = _PRIMARY_STAGES | {"rag", "llm", "total"}
_PROVIDERS = {"ollama-cpu": "ollama", "ollama-gpu": "ollama", "groq": "groq"}
SUPPORTED_PROFILES = tuple(_PROVIDERS)
PROFILE_ERROR = "profile must be ollama-cpu, ollama-gpu, or groq"
_UNDETECTED = "not detected"
_ARCHITECTURES = {
    "amd64": "x86_64", "x64": "x86_64", "x86_64": "x86_64",
    "i386": "x86", "i686": "x86", "x86": "x86",
    "arm64": "arm64", "aarch64": "arm64", "armv7l": "armv7l",
    "ppc64le": "ppc64le", "riscv64": "riscv64", "s390x": "s390x",
}


def _hardware_label(value: str | None) -> str | None:
    if value and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._()+@/-]{0,127}", value):
        return value.strip()
    return None


def _ram_bytes() -> int | None:
    try:
        if os.name == "nt":
            import ctypes

            kib = ctypes.c_ulonglong()
            if ctypes.windll.kernel32.GetPhysicallyInstalledSystemMemory(ctypes.byref(kib)):
                return kib.value * 1024
        elif hasattr(os, "sysconf"):
            size = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
            return size if size > 0 else None
    except (AttributeError, OSError, ValueError):
        pass
    return None


def _gpu_metadata() -> tuple[list[str] | str, str]:
    executable = shutil.which("nvidia-smi")
    if executable:
        try:
            raw = subprocess.check_output([executable, "-q", "-x"], stderr=subprocess.DEVNULL, timeout=2)
            root = ET.fromstring(raw)
            names = [name for node in root.findall("gpu/product_name") if (name := _hardware_label(node.text))]
            version = root.findtext("cuda_version", "")
            cuda = version if re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,2}", version) else _UNDETECTED
            return names or _UNDETECTED, cuda
        except (OSError, subprocess.SubprocessError, ET.ParseError):
            pass
    return _UNDETECTED, _UNDETECTED


def _hardware() -> dict[str, object]:
    gpu, cuda = _gpu_metadata()
    # Python's Windows processor fallback can return PROCESSOR_IDENTIFIER verbatim.
    architecture = _ARCHITECTURES.get(platform.machine().lower(), _UNDETECTED)
    processor = None if platform.system() == "Windows" else _hardware_label(platform.processor())
    return {
        "cpu": processor or architecture,
        "logical_cpus": os.cpu_count(),
        "ram_bytes": _ram_bytes(),
        "gpu": gpu,
        "cuda": cuda,
    }


def _object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _duration(value: object) -> bool:
    return type(value) in (int, float) and 0 <= value < float("inf")


def _metrics(job: dict, events: list[dict]) -> tuple[int | None, dict, dict]:
    result = _object(job.get("result"))
    stages = {}
    statuses = {}
    clause_count = None
    # Explicit terminal result fields take precedence over replayed progress.
    sources = [*events, _object(job.get("latest_progress")), job, result, _object(result.get("document"))]
    for source in sources:
        count = source.get("clause_count", source.get("clause_total"))
        if type(count) is int and count >= 0:
            clause_count = count
        stage, duration = source.get("stage"), source.get("duration_ms")
        if isinstance(stage, str) and stage in _STAGES and _duration(duration):
            stages[stage] = duration
        for stage, duration in _object(source.get("stage_ms")).items():
            if stage in _STAGES and _duration(duration):
                stages[stage] = duration
        supplied = _object(source.get("agent_statuses"))
        for agent in _AGENTS:
            status = _object(source.get(agent)).get("status", supplied.get(agent))
            if status is not None:
                statuses[agent] = status  # Observation maps unrecognized strings to unknown.
    return clause_count, stages, statuses


def _payload(case: CorpusCase) -> tuple[dict[str, object], int, str]:
    try:
        text = Path(case.path).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise ValueError(f"case {case.case_id} must reference a readable UTF-8 contract") from None
    if not 40 <= len(text) <= 120_000:
        raise ValueError(f"case {case.case_id} must contain 40 to 120,000 characters")
    if any(re.search(r"[,;\n]", name) for name in case.additional_entities):
        raise ValueError(f"case {case.case_id} additional names cannot contain API separators")
    return {
        "contract_text": text,
        "client_entity": case.client_entity,
        "counterparty_entity": case.counterparty_entity,
        "additional_entities": ", ".join(case.additional_entities),
        "le_features": case.le_features,
        "clause_deviation_score": case.clause_deviation_score,
    }, len(text), hashlib.sha256(text.encode("utf-8")).hexdigest()


def _attempt(base_url: str, payload: dict, timeout_s: float) -> tuple[dict, list[dict], float, str | None, bool]:
    started = time.perf_counter()
    deadline = started + timeout_s
    job_id = None
    try:
        job_id = submit_text(base_url, payload, _remaining(deadline))
        job = wait_for_job(base_url, job_id, _remaining(deadline))
    except BenchmarkHTTPError as exc:
        # A lost or malformed submission reply can hide a job that was accepted.
        unresolved = job_id is not None or exc.category in {"timeout", "invalid_response", "network_error"}
        return {}, [], (time.perf_counter() - started) * 1000, exc.category, unresolved

    elapsed_ms = (time.perf_counter() - started) * 1000
    failure = "job_failed" if job["status"] == "failed" else None
    events = []
    try:
        events = replay_progress(base_url, job_id, min(timeout_s, 2.0))
    except BenchmarkHTTPError:
        # The optional replay is outside the measurement and may be unavailable.
        pass
    return job, events, elapsed_ms, failure, False


def _export(output_dir: Path, rows: Sequence[Observation], metadata: dict) -> None:
    records = [json.loads(row.to_json()) for row in rows]
    (output_dir / "raw.json").write_text(json.dumps({
        "schema_version": 1, "metadata": metadata, "observations": records,
    }, allow_nan=False, indent=2) + "\n", encoding="utf-8")
    with (output_dir / "observations.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows({
            key: json.dumps(value, sort_keys=True) if isinstance(value, dict) else value
            for key, value in record.items()
        } for record in records)


def run_profile(
    profile: BenchmarkProfile, cases: Sequence[CorpusCase], repeats: int, warmups: int,
    output_dir: Path, timeout_s: float, dry_run: bool = False,
) -> list[Observation]:
    """Submit each corpus pass in order, with all warm-ups before measurement."""
    if profile.name not in _PROVIDERS:
        raise ValueError(PROFILE_ERROR)
    if type(repeats) is not int or repeats < 1 or type(warmups) is not int or warmups < 0:
        raise ValueError("repeats must be positive and warm-ups must be non-negative integers")
    _deadline(timeout_s)  # Validate timing options before I/O, including for dry runs.
    if not cases or len({case.case_id for case in cases}) != len(cases):
        raise ValueError("the batch requires a non-empty corpus with unique case IDs")
    inputs = [_payload(case) for case in cases]
    output_dir.mkdir(parents=True, exist_ok=True)
    run_id = uuid4().hex
    metadata = {
        "api_host": sanitize_api_host(profile.base_url),
        "platform": platform.system().lower(),
        "python_version": platform.python_version(),
        "provider": _PROVIDERS[profile.name],
    }
    hardware = _hardware()
    rows = []
    total = len(cases) * (warmups + repeats)
    stop_reason = None
    for pass_index in range(warmups + repeats):
        warmup = pass_index < warmups
        repetition = pass_index + 1 if warmup else pass_index - warmups + 1
        phase = "warm-up" if warmup else "measured"
        for case, (payload, input_chars, digest) in zip(cases, inputs):
            prefix = f"[{len(rows) + 1}/{total}] {profile.name} {case.case_id} {phase} {repetition}"
            print(prefix, flush=True)
            timestamp = datetime.now(timezone.utc).isoformat()
            job, events, elapsed_ms, failure, unresolved = (
                ({}, [], None, "dry_run", False) if dry_run else _attempt(profile.base_url, payload, timeout_s)
            )
            clause_count, stages, statuses = _metrics(job, events)
            server_metadata = _object(_object(job.get("result")).get("metadata"))
            rows.append(Observation(
                run_id, profile.name, case.case_id, warmup, failure is None, elapsed_ms,
                input_chars, clause_count, stages, statuses, failure,
                {
                    **metadata, "timestamp_utc": timestamp, "contract_sha256": digest,
                    "repetition": repetition, **{
                        key: server_metadata.get(key) for key in ("revision", "coi_fixture_version", "graph_ready")
                    },
                },
            ))
            print(f"  {failure or 'complete'}", flush=True)
            if unresolved:
                phase_code = "warmup" if warmup else "measured"
                stop_reason = f"unresolved_{phase_code}_{failure}"
                print(f"Stopped after an unresolved {phase} attempt. The job may still be running on the server.",
                      flush=True)
                break
        if stop_reason:
            break

    missing_counts = {stage: sum(stage not in row.stage_ms for row in rows) for stage in sorted(_PRIMARY_STAGES)}
    timing_status = "unavailable"
    if any(row.stage_ms for row in rows):
        timing_status = "partial" if any(missing_counts.values()) else "available"
    safe_metadata = {key: rows[0].metadata[key] for key in metadata if key in rows[0].metadata}
    _export(output_dir, rows, {
        **safe_metadata, "hardware": hardware,
        "run_id": run_id, "profile": profile.name, "repeats": repeats, "warmups": warmups,
        "server_timings": timing_status, "missing_stage_counts": missing_counts, "stop_reason": stop_reason,
    })
    return rows
