"""Standard-library HTTP transport for the public LexGuard job API."""

import http.client
import json
import re
import socket
import time
from concurrent.futures import Future
from threading import TIMEOUT_MAX, Thread
from urllib.parse import urlsplit

from .schema import BenchmarkProfile


_POLL_INTERVAL_S = 0.1
_MAX_RESPONSE_BYTES = 32 * 1024 * 1024
_EVENT_LIMIT_BYTES = 4 * 1024 * 1024
_JOB_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_TIMEOUT_MESSAGE = "LexGuard exceeded the per-job timeout."


class BenchmarkHTTPError(Exception):
    """A transport failure whose message is safe for users and logs."""

    def __init__(self, category: str, message: str):
        super().__init__(message)
        self.category = category


class _DeadlineConnection(http.client.HTTPConnection):
    def __init__(self, host: str, port: int | None, deadline: float):
        super().__init__(host, port, timeout=_remaining(deadline))
        self.deadline = deadline
        self.transport: socket.socket | None = None

    def connect(self) -> None:
        super().connect()
        # Keep the socket even when getresponse() transfers ownership to the response.
        self.transport = self.sock
        _remaining(self.deadline)

    def interrupt(self) -> None:
        transport = self.transport
        if transport is not None:
            try:
                transport.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # The exchange may already have closed the socket.


class _DeadlineHTTPSConnection(_DeadlineConnection, http.client.HTTPSConnection):
    pass


def _deadline(timeout_s: float) -> float:
    if type(timeout_s) not in (float, int) or not 0 < timeout_s <= TIMEOUT_MAX:
        raise ValueError("timeout must be a positive number of seconds within the supported range")
    return time.perf_counter() + timeout_s


def _remaining(deadline: float) -> float:
    remaining = deadline - time.perf_counter()
    if remaining <= 0:
        raise BenchmarkHTTPError("timeout", _TIMEOUT_MESSAGE)
    return remaining


def _api_url(base_url: str, path: str) -> str:
    BenchmarkProfile("http-client", "HTTP client", base_url)
    return base_url.rstrip("/") + path


def _job_url(base_url: str, job_id: str) -> str:
    if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id):
        raise BenchmarkHTTPError("invalid_response", "LexGuard returned an invalid job identifier.")
    return _api_url(base_url, f"/api/jobs/{job_id}")


def _read_response(connection: _DeadlineConnection, path: str, content_type: str,
                   limit: int, body: bytes | None) -> bytes:
    headers = {"Accept": content_type, "Connection": "close"}
    method = "GET"
    if body is not None:
        method = "POST"
        headers["Content-Type"] = "application/json"
    try:
        _remaining(connection.deadline)
        connection.request(method, path, body, headers)
        with connection.getresponse() as response:
            if not 200 <= response.status < 300:
                raise BenchmarkHTTPError("http_error", f"LexGuard returned HTTP {response.status}.")
            if response.headers.get_content_type() != content_type:
                raise BenchmarkHTTPError("invalid_response", "LexGuard returned an unexpected content type.")
            data = bytearray()
            while True:
                _remaining(connection.deadline)
                chunk = response.read1(min(65_536, limit + 1 - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > limit:
                    raise BenchmarkHTTPError("invalid_response", "LexGuard's response exceeds the client limit.")
            return bytes(data)
    except TimeoutError:
        raise BenchmarkHTTPError("timeout", _TIMEOUT_MESSAGE) from None
    except (OSError, http.client.HTTPException, ValueError):
        raise BenchmarkHTTPError("network_error", "Could not communicate with the LexGuard API.") from None
    finally:
        connection.close()


def _request(url: str, deadline: float, limit: int, content_type: str, body: bytes | None = None) -> bytes:
    target = urlsplit(url)
    connection_type = _DeadlineHTTPSConnection if target.scheme == "https" else _DeadlineConnection
    connection = connection_type(target.hostname, target.port, deadline)
    response = Future[bytes]()

    def exchange() -> None:
        try:
            response.set_result(_read_response(connection, target.path, content_type, limit, body))
        except Exception as exc:
            response.set_exception(exc)

    # Socket timeouts alone permit a peer to drip bytes indefinitely. Bound the
    # whole blocking exchange, including DNS, and shut down any connected socket.
    Thread(target=exchange, daemon=True).start()
    try:
        data = response.result(timeout=_remaining(deadline))
    except TimeoutError:
        connection.interrupt()
        raise BenchmarkHTTPError("timeout", _TIMEOUT_MESSAGE) from None
    except BenchmarkHTTPError:
        connection.interrupt()
        _remaining(deadline)
        raise
    _remaining(deadline)
    return data


def _json_request(url: str, deadline: float, body: bytes | None = None) -> dict[str, object]:
    data = _request(url, deadline, _MAX_RESPONSE_BYTES, "application/json", body)
    try:
        decoded = json.loads(data)
    except (ValueError, RecursionError):
        decoded = None
    if not isinstance(decoded, dict):
        raise BenchmarkHTTPError("invalid_response", "LexGuard returned an invalid JSON object.")
    _remaining(deadline)
    return decoded


def submit_text(base_url: str, payload: dict[str, object], timeout_s: float) -> str:
    """Submit text to LexGuard once and return the job identifier."""
    deadline = _deadline(timeout_s)
    url = _api_url(base_url, "/api/contracts/text")
    body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    job_id = _json_request(url, deadline, body).get("job_id")
    if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id):
        raise BenchmarkHTTPError("invalid_response", "LexGuard returned an invalid job identifier.")
    return job_id


def wait_for_job(base_url: str, job_id: str, timeout_s: float) -> dict[str, object]:
    """Poll until the API reports complete or failed, or the deadline expires."""
    deadline = _deadline(timeout_s)
    url = _job_url(base_url, job_id)
    while True:
        job = _json_request(url, deadline)
        status = job.get("status")
        if status in ("complete", "failed"):
            return job
        if status not in ("queued", "running"):
            raise BenchmarkHTTPError("protocol_error", "LexGuard returned an unknown job state.")
        time.sleep(min(_POLL_INTERVAL_S, _remaining(deadline)))


def replay_progress(base_url: str, job_id: str, timeout_s: float) -> list[dict[str, object]]:
    """Read optional SSE progress after the job reaches a terminal state."""
    url = _job_url(base_url, job_id) + "/events"
    raw = _request(url, _deadline(timeout_s), _EVENT_LIMIT_BYTES, "text/event-stream")
    events = []
    data_lines = []
    for line in raw.decode("utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line.startswith("data:"):
            data_lines.append(line[5:].removeprefix(" "))
        elif not line and data_lines:
            try:
                event = json.loads("\n".join(data_lines))
            except (ValueError, RecursionError):
                event = None
            if isinstance(event, dict):
                events.append(event)
            data_lines.clear()
    return events
