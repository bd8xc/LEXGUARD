import csv
import json
import pickle
import socket
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace

import pytest

from lexguard_bench.aggregate import summarize
from lexguard_bench.schema import Observation, load_manifest


MANIFEST = Path(__file__).resolve().parents[1] / "corpus" / "manifest.json"
PRIVATE = "private-contract-and-provider-secret"


@pytest.fixture
def api():
    state = SimpleNamespace(requests=[], payloads=[], hosts=[], polls=0, mode="complete", responses={})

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
            state.hosts.append(self.headers["Host"])
            state.polls = 0
            if state.mode == "http_error":
                self.send(503, {"detail": PRIVATE})
            elif isinstance(state.mode, int):
                self.send(state.mode, {"detail": PRIVATE})
            elif state.mode == "redirect":
                self.send_response(307)
                self.send_header("Location", "/unexpected")
                self.end_headers()
            elif state.mode == "disconnect":
                self.close_connection = True
            elif state.mode == "drip_headers":
                self.wfile.write(b"HTTP/1.1 202 Accepted\r\nContent-Type: application/json\r\nX-Slow: ")
                try:
                    for _ in range(65):
                        self.wfile.write(b"a")
                        time.sleep(0.02)
                    self.wfile.write(b'\r\n\r\n{"job_id":"job-1"}')
                except OSError:
                    pass
            else:
                self.send(202, {"job_id": "job-1", "status": "queued"})

        def do_GET(self):
            state.requests.append(self.path)
            if self.path in state.responses:
                content_type, data = state.responses[self.path]
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.end_headers()
                self.wfile.write(data)
                return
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
            if state.mode == "drip_body":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                try:
                    self.wfile.write(b"{")
                    for _ in range(65):
                        time.sleep(0.02)
                        self.wfile.write(b" ")
                except OSError:
                    pass
            elif state.mode == "malformed_poll" and len(state.payloads) == 2:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"status":')
            elif state.mode == "malformed_terminal" and len(state.payloads) == 2:
                self.send(200, {"status": "complete", "result": PRIVATE})
            elif state.mode == "wrong_job" and len(state.payloads) == 2:
                self.send(200, {"status": "complete", "result": {}, "job_id": "another-job"})
            elif state.mode == "failed":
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


def test_dripping_http_headers_obey_total_deadline(api):
    from lexguard_bench.http_client import BenchmarkHTTPError, submit_text

    api.mode = "drip_headers"
    start = time.perf_counter()
    with pytest.raises(BenchmarkHTTPError) as exc:
        submit_text(api.url, {"contract_text": PRIVATE}, 0.2)
    assert exc.value.category == "timeout"
    assert time.perf_counter() - start < 0.6


@pytest.mark.parametrize("mode", ["timeout", "drip_headers"])
def test_unresolved_warmup_stops_batch_and_exports_attempt(api, tmp_path, capsys, mode):
    from lexguard_bench.runner import run_profile

    api.mode = mode
    cases, profiles = load_manifest(MANIFEST)
    row, = run_profile(replace(profiles[0], base_url=api.url), cases, 2, 1, tmp_path, 0.2)
    assert row.warmup and row.failure_category == "timeout"
    assert api.requests.count("/api/contracts/text") == 1
    assert ("/api/jobs/job-1" in api.requests) == (mode == "timeout")
    raw = json.loads((tmp_path / "raw.json").read_text(encoding="utf-8"))
    assert raw["metadata"]["stop_reason"] == "unresolved_warmup_timeout"
    assert raw["observations"] == [json.loads(row.to_json())]
    assert len(list(csv.DictReader((tmp_path / "observations.csv").read_text().splitlines()))) == 1
    assert "Stopped" in capsys.readouterr().out


@pytest.mark.parametrize("arguments", [
    [f"http://user:{PRIVATE}@localhost"],
    ["run", "--repeats", f"http://user:{PRIVATE}@localhost"],
    ["run", "--warmups", PRIVATE],
    ["run", "--timeout", PRIVATE],
    ["run", "--base-url", f"--{PRIVATE}"],
])
def test_parser_does_not_echo_bad_arguments(capsys, arguments):
    from lexguard_bench.cli import main

    with pytest.raises(SystemExit) as err:
        main(arguments)
    assert err.value.code == 2
    captured = capsys.readouterr()
    assert PRIVATE not in captured.err + captured.out


def test_cli_does_not_echo_manifest_controlled_values(tmp_path, capsys):
    from lexguard_bench.cli import main

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    (tmp_path / "short.txt").write_text("Too short", encoding="utf-8")
    manifest["cases"] = [{**manifest["cases"][0], "case_id": PRIVATE, "path": "short.txt"}]
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(SystemExit) as err:
        main(["run", "--base-url", "http://localhost", "--profile", "groq", "--manifest",
              str(manifest_path), "--output", str(tmp_path / "out"), "--dry-run"])
    assert err.value.code == 2
    assert PRIVATE not in capsys.readouterr().err


@pytest.mark.parametrize(("machine", "expected"), [("AMD64", "x86_64"), (PRIVATE, "not detected")])
def test_windows_cpu_fallback_does_not_copy_environment(monkeypatch, machine, expected):
    from lexguard_bench import runner

    monkeypatch.setenv("PROCESSOR_IDENTIFIER", PRIVATE)
    monkeypatch.setattr(runner.platform, "system", lambda: "Windows")
    monkeypatch.setattr(runner.platform, "processor", lambda: runner.os.environ["PROCESSOR_IDENTIFIER"])
    monkeypatch.setattr(runner.platform, "machine", lambda: machine)
    monkeypatch.setattr(runner, "_gpu_metadata", lambda: ("not detected", "not detected"))
    assert runner._hardware()["cpu"] == expected


@pytest.mark.parametrize("dry_run", [False, True])
def test_runner_rejects_unsupported_profile_before_any_io(api, tmp_path, dry_run):
    from lexguard_bench.runner import run_profile

    cases, profiles = load_manifest(MANIFEST)
    output = tmp_path / "unexpected"
    profile = replace(profiles[0], name="custom-profile", base_url=api.url)
    with pytest.raises(ValueError, match="profile must be"):
        run_profile(profile, cases, 1, 0, output, 1, dry_run=dry_run)
    assert not api.requests and not output.exists()


def test_dripping_poll_body_obeys_total_deadline(api):
    from lexguard_bench.http_client import BenchmarkHTTPError, wait_for_job

    api.mode = "drip_body"
    started = time.perf_counter()
    with pytest.raises(BenchmarkHTTPError) as err:
        wait_for_job(api.url, "job-1", 0.2)
    assert err.value.category == "timeout"
    assert time.perf_counter() - started < 0.6


@pytest.mark.parametrize("malformed", [False, True])
def test_slow_json_decoding_obeys_same_deadline(api, monkeypatch, malformed):
    from lexguard_bench import http_client

    loads = json.loads

    def slow_loads(data):
        if isinstance(data, bytes) and b'"job_id"' in data:
            time.sleep(0.9)
            if malformed:
                return loads(b'{"token":')
        return loads(data)

    monkeypatch.setattr(http_client.json, "loads", slow_loads)
    started = time.perf_counter()
    with pytest.raises(http_client.BenchmarkHTTPError) as err:
        http_client.submit_text(api.url, {"contract_text": PRIVATE}, 0.2)
    assert time.perf_counter() - started < 0.6
    assert err.value.category == "timeout"


@pytest.mark.parametrize(("mode", "slow_decode", "category"), [
    ("malformed_poll", True, "timeout"),
    ("malformed_poll", False, "invalid_response"),
    ("malformed_terminal", False, "invalid_response"),
    ("wrong_job", False, "protocol_error"),
])
def test_unresolved_poll_stops_batch_and_preserves_previous_attempts(api, tmp_path, monkeypatch,
                                                                    mode, slow_decode, category):
    from lexguard_bench import http_client
    from lexguard_bench.runner import run_profile

    loads = json.loads

    def slow_loads(data):
        if data == b'{"status":':
            time.sleep(0.9)
        return loads(data)

    if slow_decode:
        monkeypatch.setattr(http_client.json, "loads", slow_loads)
    api.mode = mode
    cases, profiles = load_manifest(MANIFEST)
    rows = run_profile(replace(profiles[0], base_url=api.url), cases, 1, 1, tmp_path, 0.35)
    assert [row.case_id for row in rows] == ["alpha", "beta"]
    assert all(row.warmup for row in rows)
    assert rows[0].completed and rows[1].failure_category == category
    assert len(api.payloads) == 2
    raw = json.loads((tmp_path / "raw.json").read_text(encoding="utf-8"))
    assert raw["metadata"]["stop_reason"] == f"unresolved_warmup_{category}"
    assert raw["observations"] == [json.loads(row.to_json()) for row in rows]
    assert len(list(csv.DictReader((tmp_path / "observations.csv").read_text().splitlines()))) == 2


@pytest.mark.parametrize(("scheme", "port"), [("http", 80), ("https", 443)])
def test_default_ports_for_ipv6_literals(api, monkeypatch, scheme, port):
    from lexguard_bench.http_client import BenchmarkHTTPError, submit_text

    create_connection = socket.create_connection
    addresses = []

    def connect(address, timeout, source_address):
        addresses.append(address)
        if scheme == "https":
            raise OSError(PRIVATE)
        return create_connection(("127.0.0.1", int(api.url.rsplit(":", 1)[1])), timeout, source_address)

    monkeypatch.setattr(socket, "create_connection", connect)
    if scheme == "http":
        assert submit_text("http://[::1]", {"contract_text": PRIVATE}, 1) == "job-1"
        assert api.hosts == ["[::1]"]
    else:
        with pytest.raises(BenchmarkHTTPError) as err:
            submit_text("https://[::1]", {"contract_text": PRIVATE}, 1)
        assert err.value.category == "network_error"
        assert PRIVATE not in str(err.value) and "::1" not in str(err.value)
    assert addresses == [("::1", port)]


@pytest.mark.parametrize("url", [f"http://user:{PRIVATE}@[::1]", f"http://[fe80::1%25{PRIVATE}]"])
def test_rejected_ipv6_authority_is_sanitized(api, url):
    from lexguard_bench.http_client import submit_text

    with pytest.raises(ValueError) as err:
        submit_text(url, {"contract_text": PRIVATE}, 1)
    assert PRIVATE not in str(err.value) and "::1" not in str(err.value)
    assert not api.requests


def test_native_large_json_cannot_hold_caller_past_deadline(api, monkeypatch):
    from lexguard_bench import http_client

    response = b'{"status":"complete","result":{"rows":[' + b'{"x":1},' * 2_000_000 + b'{}]}}'
    monkeypatch.setattr(http_client, "_read_response", lambda *args: response)
    started = time.perf_counter()
    with pytest.raises(http_client.BenchmarkHTTPError) as err:
        http_client.wait_for_job(api.url, "job-1", 0.05)
    assert err.value.category == "timeout"
    assert time.perf_counter() - started < 0.3


def test_large_json_preserves_lexguard_response_fields(api, monkeypatch):
    from lexguard_bench import http_client

    result = {"rows": [None, True, False, 4, -6.5e-9, {"unicode": "😀\\\n" * 24000}]}
    response = json.dumps({"status": "complete", "result": result}).encode()
    assert 128_000 < len(response) < 32 * 1024 * 1024
    monkeypatch.setattr(http_client, "_read_response", lambda *args: response)
    assert http_client.wait_for_job(api.url, "job-1", 2)["result"] == result


@pytest.mark.parametrize("source", ["poll", "events"])
@pytest.mark.parametrize("token", [
    "0." + "1" * 10000,
    "1e+" + "0" * 10000 + "1",
    "-" + "9" * 10000 + ".0",
], ids=["fraction", "exponent", "overflow"])
def test_large_json_accepts_long_numeric_tokens(api, source, token):
    from lexguard_bench.http_client import replay_progress, wait_for_job

    response = ('{"status":"complete","result":{"number":' + token + '}}').encode()
    expected = json.loads(response)["result"]["number"]
    if source == "poll":
        api.responses["/api/jobs/job-1"] = ("application/json", response)
        decoded = wait_for_job(api.url, "job-1", 2)
    else:
        api.responses["/api/jobs/job-1/events"] = ("text/event-stream", b"data: " + response + b"\n\n")
        decoded, = replay_progress(api.url, "job-1", 2)
    assert decoded["result"]["number"] == expected


@pytest.mark.parametrize("source", ["poll", "events"])
def test_large_json_accepts_native_supported_nesting(api, source):
    from lexguard_bench.http_client import replay_progress, wait_for_job

    response = ('{"status":"complete","result":{"nested":' + '[' * 600 + '42' + ']' * 600
                + ',"padding":"' + 'p' * 9000 + '"}}').encode()
    json.loads(response)  # Native JSON decoding accepts this nesting depth.
    if source == "poll":
        api.responses["/api/jobs/job-1"] = ("application/json", response)
        decoded = wait_for_job(api.url, "job-1", 2)
    else:
        api.responses["/api/jobs/job-1/events"] = ("text/event-stream", b"data: " + response + b"\n\n")
        decoded, = replay_progress(api.url, "job-1", 2)
    nested = decoded["result"]["nested"]
    for _ in range(600):
        assert isinstance(nested, list) and len(nested) == 1
        nested = nested[0]
    assert nested == 42
    assert decoded["result"]["padding"] == "p" * 9000


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16", "utf-32"])
def test_large_json_preserves_native_byte_encodings(api, encoding):
    from lexguard_bench.http_client import wait_for_job

    result = {"text": "\U0001f600" * 9000}
    response = json.dumps({"status": "complete", "result": result}, ensure_ascii=False).encode(encoding)
    api.responses["/api/jobs/job-1"] = ("application/json", response)
    assert wait_for_job(api.url, "job-1", 2)["result"] == result


@pytest.mark.parametrize("source", ["poll", "events"])
def test_large_malformed_json_is_sanitized_or_skipped(api, source):
    from lexguard_bench.http_client import BenchmarkHTTPError, replay_progress, wait_for_job

    response = ('{"private":"' + PRIVATE * 500 + '","bad":1e+}').encode()
    if source == "poll":
        api.responses["/api/jobs/job-1"] = ("application/json", response)
        with pytest.raises(BenchmarkHTTPError) as err:
            wait_for_job(api.url, "job-1", 2)
        assert err.value.category == "invalid_response"
        assert PRIVATE not in str(err.value)
    else:
        api.responses["/api/jobs/job-1/events"] = (
            "text/event-stream", b"data: " + response + b'\n\ndata: {"stage":"cl"}\n\n',
        )
        assert replay_progress(api.url, "job-1", 2) == [{"stage": "cl"}]


def test_large_json_decoder_child_is_reaped_after_timeout(api, monkeypatch):
    from lexguard_bench import http_client

    spawned = Event()
    children = []
    popen = http_client.subprocess.Popen

    def start_child(*args, **kwargs):
        child = popen(*args, **kwargs)
        children.append(child)
        spawned.set()
        return child

    monkeypatch.setattr(http_client.subprocess, "Popen", start_child)
    monkeypatch.setattr(http_client, "_JSON_DECODER", "import time; time.sleep(10)")
    api.responses["/api/jobs/job-1"] = ("application/json", b" " * 9000 + b"{}")
    started = time.perf_counter()
    with pytest.raises(http_client.BenchmarkHTTPError) as err:
        http_client.wait_for_job(api.url, "job-1", 0.2)
    assert err.value.category == "timeout"
    assert time.perf_counter() - started < 0.6
    assert spawned.wait(1)
    assert children[0].wait(timeout=1) != 0


def test_large_json_result_reconstruction_obeys_deadline():
    from lexguard_bench import http_client

    # Exercise the IPC reconstruction independently of child startup/JSON work.
    data = pickle.dumps({"rows": [{"x": 1} for _ in range(200_000)]}, protocol=4)
    started = time.perf_counter()
    with pytest.raises(http_client.BenchmarkHTTPError) as err:
        http_client._DeadlineUnpickler(data, started + 0.05).load()
    assert err.value.category == "timeout"
    assert time.perf_counter() - started < 0.3


@pytest.mark.parametrize("failure", ["startup", "child_exit"])
def test_large_json_decoder_failure_is_sanitized(api, monkeypatch, failure):
    from lexguard_bench import http_client

    if failure == "startup":
        def unavailable(*args, **kwargs):
            raise OSError(PRIVATE)
        monkeypatch.setattr(http_client.subprocess, "Popen", unavailable)
    else:
        monkeypatch.setattr(http_client, "_JSON_DECODER", f"raise RuntimeError({PRIVATE!r})")
    api.responses["/api/jobs/job-1"] = ("application/json", b" " * 9000 + b"{}")
    with pytest.raises(http_client.BenchmarkHTTPError) as err:
        http_client.wait_for_job(api.url, "job-1", 2)
    assert err.value.category == "unavailable"
    assert PRIVATE not in str(err.value)


@pytest.mark.parametrize("status", [408, 502, 504])
def test_ambiguous_http_submission_stops_before_measured_work(api, tmp_path, status):
    from lexguard_bench.runner import run_profile

    api.mode = status
    cases, profiles = load_manifest(MANIFEST)
    row, = run_profile(replace(profiles[0], base_url=api.url), cases[:1], 1, 1, tmp_path, 1)
    assert row.warmup and row.failure_category == "http_error"
    assert api.requests == ["/api/contracts/text"]
    raw = (tmp_path / "raw.json").read_text(encoding="utf-8")
    assert PRIVATE not in raw
    artifact = json.loads(raw)
    assert artifact["metadata"]["stop_reason"] == "unresolved_warmup_http_error"
    assert artifact["observations"] == [json.loads(row.to_json())]
    assert len(list(csv.DictReader((tmp_path / "observations.csv").read_text().splitlines()))) == 1
