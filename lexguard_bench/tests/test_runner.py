import csv
import json
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import pytest

from lexguard_bench.aggregate import summarize
from lexguard_bench.schema import Observation, load_manifest


MANIFEST = Path(__file__).resolve().parents[1] / "corpus" / "manifest.json"
PRIVATE = "private-contract-and-provider-secret"


@pytest.fixture
def api():
    state = SimpleNamespace(requests=[], payloads=[], polls=0, mode="complete")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, code, body, content_type="application/json"):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.end_headers()
            data = json.dumps(body) if content_type == "application/json" else body
            self.wfile.write(data.encode())

        def do_POST(self):
            state.requests.append(self.path)
            state.payloads.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            state.polls = 0
            if state.mode == "http_error":
                self.send(503, {"detail": PRIVATE})
            elif state.mode == "redirect":
                self.send_response(307)
                self.send_header("Location", "/unexpected")
                self.end_headers()
            elif state.mode == "disconnect":
                self.close_connection = True
            else:
                self.send(202, {"job_id": "job-1", "status": "queued"})

        def do_GET(self):
            state.requests.append(self.path)
            if self.path == "/api/jobs/job-1/events":
                if state.mode == "no_events":
                    self.send(404, {"detail": PRIVATE})
                    return
                if state.mode == "slow_events":
                    time.sleep(0.3)
                terminal = "failed" if state.mode == "failed" else "complete"
                events = (
                    ': keep-alive\n\n'
                    'id: 1\nevent: progress\ndata: {"stage":"cl",\n'
                    'data: "duration_ms":7,"clause_total":9}\n\n'
                    'event: progress\ndata: {invalid JSON}\n\n'
                    'event: progress\ndata: {"stage":"llm","duration_ms":NaN}\n\n'
                    'event: progress\ndata: {"stage":"cr","duration_ms":true}\n\n'
                    f'event: progress\ndata: {{"stage":"{PRIVATE}","duration_ms":4}}\n\n'
                    f'event: {terminal}\ndata: {{}}\n\n'
                )
                self.send(200, events, "text/event-stream")
                return
            if self.path != "/api/jobs/job-1":
                self.send(404, {})
                return
            state.polls += 1
            if state.mode == "failed":
                self.send(200, {"status": "failed", "error": PRIVATE})
            elif state.mode == "invalid":
                self.send(200, {"status": PRIVATE})
            elif state.mode == "timeout" or state.polls == 1:
                self.send(200, {"status": "running"})
            else:
                self.send(200, {"status": "complete", "result": {
                    "document": {"clause_count": 3, "text": PRIVATE},
                    "cr": {"status": "incomplete", "detail": PRIVATE},
                    "cl": {"status": PRIVATE, "findings": [PRIVATE]},
                    "coi": {"status": "unavailable"},
                    "le": {"status": "skipped"},
                    "outputs": {"json": PRIVATE},
                    "stage_ms": {"extract": 1.5, "coi": -5, PRIVATE: 2},
                }})

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        state.url = f"http://127.0.0.1:{server.server_port}"
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            yield state
        finally:
            server.shutdown()
            thread.join()


def test_http_submits_and_polls_until_terminal(api):
    from lexguard_bench.http_client import submit_text, wait_for_job

    payload = {"contract_text": PRIVATE}
    job_id = submit_text(api.url, payload, 1)
    assert wait_for_job(api.url, job_id, 1)["status"] == "complete"
    assert api.payloads == [payload]
    assert api.requests == ["/api/contracts/text", "/api/jobs/job-1", "/api/jobs/job-1"]
    api.mode = "failed"
    assert wait_for_job(api.url, job_id, 1)["status"] == "failed"


def test_batch_records_metadata_and_is_compatible_with_aggregation(api, tmp_path, capsys):
    from lexguard_bench.runner import run_profile

    cases, profiles = load_manifest(MANIFEST)
    inputs = [Path(case.path).read_text(encoding="utf-8") for case in cases]
    rows = run_profile(replace(profiles[0], base_url=api.url), cases, 2, 1, tmp_path, 2)
    assert [row.case_id for row in rows] == ["alpha", "beta"] * 3
    assert [row.warmup for row in rows] == [True, True, False, False, False, False]
    assert [row.metadata["repetition"] for row in rows] == [1, 1, 1, 1, 2, 2]
    assert len({row.run_id for row in rows}) == 1
    assert [payload["contract_text"] for payload in api.payloads] == inputs * 3
    assert api.payloads[1] == {
        "contract_text": inputs[1], "client_entity": cases[1].client_entity,
        "counterparty_entity": cases[1].counterparty_entity,
        "additional_entities": ", ".join(cases[1].additional_entities),
        "le_features": cases[1].le_features, "clause_deviation_score": cases[1].clause_deviation_score,
    }
    for row in rows:
        assert row.completed and row.total_ms > 0 and row.clause_count == 3
        assert row.stage_ms == {"extract": 1.5, "cl": 7}
        assert row.agent_statuses == {"cr": "incomplete", "cl": "unknown", "coi": "unavailable", "le": "skipped"}
        assert row.metadata["api_host"] == "127.0.0.1"
        assert row.metadata["provider"] == "ollama"

    raw = (tmp_path / "raw.json").read_text(encoding="utf-8")
    csv_text = (tmp_path / "observations.csv").read_text(encoding="utf-8")
    artifact = json.loads(raw)
    assert artifact["schema_version"] == 1
    assert artifact["metadata"]["python_version"]
    assert artifact["metadata"]["hardware"]["gpu"]
    assert artifact["metadata"]["server_timings"] == "partial"
    restored = [Observation.from_json(json.dumps(row)) for row in artifact["observations"]]
    assert restored == rows
    assert summarize(restored)["profiles"]["ollama-cpu"]["measured"]["timing_samples"] == 4
    csv_rows = list(csv.DictReader(csv_text.splitlines()))
    assert len(csv_rows) == 6 and json.loads(csv_rows[0]["stage_ms"]) == rows[0].stage_ms
    logs = capsys.readouterr().out
    assert "warm-up" in logs and "6/6" in logs
    for text in (PRIVATE, api.url, *inputs):
        assert all(text not in output for output in (raw, csv_text, logs))


@pytest.mark.parametrize(("mode", "category"), [
    ("timeout", "timeout"), ("failed", "job_failed"), ("invalid", "protocol_error"),
    ("http_error", "http_error"), ("redirect", "http_error"), ("disconnect", "network_error"),
])
def test_failed_observation_uses_only_fixed_categories(api, tmp_path, capsys, mode, category):
    from lexguard_bench.runner import run_profile

    api.mode = mode
    cases, profiles = load_manifest(MANIFEST)
    row, = run_profile(replace(profiles[0], base_url=api.url), cases[:1], 1, 0, tmp_path, 0.2)
    assert not row.completed and row.failure_category == category
    assert row.total_ms is not None
    assert row.stage_ms == ({"cl": 7} if mode == "failed" else {})
    assert PRIVATE not in (tmp_path / "raw.json").read_text(encoding="utf-8")
    assert PRIVATE not in capsys.readouterr().out
    assert "/unexpected" not in api.requests
    if mode == "timeout":
        assert row.total_ms < 800


@pytest.mark.parametrize("mode", ["no_events", "slow_events"])
def test_optional_events_do_not_change_completion_or_client_latency(api, tmp_path, mode):
    from lexguard_bench.runner import run_profile

    api.mode = mode
    cases, profiles = load_manifest(MANIFEST)
    started = time.perf_counter()
    row, = run_profile(replace(profiles[0], base_url=api.url), cases[:1], 1, 0, tmp_path, 1)
    assert row.completed
    if mode == "slow_events":
        assert (time.perf_counter() - started) * 1000 - row.total_ms >= 200


def test_cli_dry_run_and_validation(api, tmp_path, capsys):
    from lexguard_bench.cli import main

    args = ["run", "--base-url", api.url, "--profile", "groq", "--manifest", str(MANIFEST),
            "--output", str(tmp_path), "--repeats", "2", "--warmups", "1", "--dry-run"]
    assert main(args) == 0
    assert not api.requests
    artifact = json.loads((tmp_path / "raw.json").read_text(encoding="utf-8"))
    assert len(artifact["observations"]) == 6
    assert artifact["metadata"]["server_timings"] == "unavailable"
    assert all(row["failure_category"] == "dry_run" and row["total_ms"] is None
               for row in artifact["observations"])
    with pytest.raises(SystemExit) as exc:
        main([*args, "--base-url", f"http://user:{PRIVATE}@localhost"])
    assert exc.value.code == 2 and PRIVATE not in capsys.readouterr().err
