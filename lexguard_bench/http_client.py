"""Standard-library HTTP transport for the public LexGuard job API."""

import http.client
import json
import math
import re
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .schema import BenchmarkProfile


_POLL_INTERVAL_S = 0.1
_MAX_RESPONSE_BYTES = 32 * 1024 * 1024
_EVENT_LIMIT_BYTES = 4 * 1024 * 1024
_JOB_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")


class BenchmarkHTTPError(Exception):
    """A transport failure whose message is safe for users and logs."""

    def __init__(self, category: str, message: str):
        super().__init__(message)
        self.category = category


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# Use the caller's endpoint directly and never forward a submission via redirect.
_OPENER = build_opener(ProxyHandler({}), _NoRedirects())


def _deadline(timeout_s: float) -> float:
    if type(timeout_s) not in (float, int) or not 0 < timeout_s < math.inf:
        raise ValueError("timeout must be a positive finite number of seconds")
    return time.perf_counter() + timeout_s


def _remaining(deadline: float) -> float:
    remaining = deadline - time.perf_counter()
    if remaining <= 0:
        raise BenchmarkHTTPError("timeout", "LexGuard exceeded the per-job timeout.")
    return remaining


def _api_url(base_url: str, path: str) -> str:
    BenchmarkProfile("http-client", "HTTP client", base_url)
    return base_url.rstrip("/") + path


def _job_url(base_url: str, job_id: str) -> str:
    if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id):
        raise BenchmarkHTTPError("invalid_response", "LexGuard returned an invalid job identifier.")
    return _api_url(base_url, f"/api/jobs/{job_id}")


def _request(request: Request, deadline: float, limit: int, content_type: str) -> bytes:
    try:
        with _OPENER.open(request, timeout=_remaining(deadline)) as response:
            if response.headers.get_content_type() != content_type:
                raise BenchmarkHTTPError("invalid_response", "LexGuard returned an unexpected content type.")
            data = bytearray()
            while True:
                _remaining(deadline)
                chunk = response.read1(min(65_536, limit + 1 - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > limit:
                    raise BenchmarkHTTPError("invalid_response", "LexGuard's response exceeds the client limit.")
            _remaining(deadline)
            return bytes(data)
    except HTTPError as exc:
        exc.close()
        raise BenchmarkHTTPError("http_error", f"LexGuard returned HTTP {exc.code}.") from None
    except (TimeoutError, URLError, OSError, http.client.HTTPException, ValueError) as exc:
        reason = exc.reason if isinstance(exc, URLError) else exc
        if isinstance(reason, TimeoutError):
            raise BenchmarkHTTPError("timeout", "LexGuard exceeded the per-job timeout.") from None
        raise BenchmarkHTTPError("network_error", "Could not communicate with the LexGuard API.") from None


def _json_request(request: Request, deadline: float) -> dict[str, object]:
    data = _request(request, deadline, _MAX_RESPONSE_BYTES, "application/json")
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
    request = Request(
        _api_url(base_url, "/api/contracts/text"),
        data=json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    job_id = _json_request(request, deadline).get("job_id")
    if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id):
        raise BenchmarkHTTPError("invalid_response", "LexGuard returned an invalid job identifier.")
    return job_id


def wait_for_job(base_url: str, job_id: str, timeout_s: float) -> dict[str, object]:
    """Poll until the API reports complete or failed, or the deadline expires."""
    deadline = _deadline(timeout_s)
    request = Request(_job_url(base_url, job_id), headers={"Accept": "application/json"})
    while True:
        job = _json_request(request, deadline)
        status = job.get("status")
        if status in ("complete", "failed"):
            return job
        if status not in ("queued", "running"):
            raise BenchmarkHTTPError("protocol_error", "LexGuard returned an unknown job state.")
        time.sleep(min(_POLL_INTERVAL_S, _remaining(deadline)))


def replay_progress(base_url: str, job_id: str, timeout_s: float) -> list[dict[str, object]]:
    """Read optional SSE progress after the job reaches a terminal state."""
    request = Request(_job_url(base_url, job_id) + "/events", headers={"Accept": "text/event-stream"})
    raw = _request(request, _deadline(timeout_s), _EVENT_LIMIT_BYTES, "text/event-stream")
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
