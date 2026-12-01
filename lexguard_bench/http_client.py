"""Standard-library HTTP transport for the public LexGuard job API."""

import http.client
import io
import json
import re
import socket
import time
from collections.abc import Callable
from concurrent.futures import Future
from threading import TIMEOUT_MAX, Thread
from typing import TypeVar
from urllib.parse import urlsplit

from .schema import BenchmarkProfile


_POLL_INTERVAL_S = 0.1
_MAX_RESPONSE_BYTES = 32 * 1024 * 1024
_EVENT_LIMIT_BYTES = 4 * 1024 * 1024
_JOB_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_TIMEOUT_MESSAGE = "LexGuard exceeded the per-job timeout."
_Decoded = TypeVar("_Decoded")
_JSON_CHUNK = 8 * 1024
_JSON_WHITESPACE = re.compile(r"[ \t\n\r]*")
_JSON_STRING_RUN = re.compile(r'[^"\\\x00-\x1f]*')
_JSON_NUMBER_RUN = re.compile(r"[-+0-9.eE]+")
_SURROGATE_PAIR = re.compile(r"\\u[dD][89a-bA-B][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}")
_JSON_LITERALS = ("true", "false", "null", "NaN", "Infinity", "-Infinity")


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


def _request(url: str, deadline: float, limit: int, content_type: str,
             decode: Callable[[bytes, float], _Decoded], body: bytes | None = None) -> _Decoded:
    target = urlsplit(url)
    connection_type = _DeadlineHTTPSConnection if target.scheme == "https" else _DeadlineConnection
    # An explicit port prevents http.client from splitting an IPv6 literal on a colon.
    # BenchmarkProfile has already rejected credentials and scoped addresses.
    port = target.port if target.port is not None else connection_type.default_port
    connection = None
    response = Future[_Decoded]()

    def exchange() -> None:
        nonlocal connection
        try:
            try:
                connection = connection_type(target.hostname, port, deadline)
            except (OSError, http.client.HTTPException, ValueError):
                raise BenchmarkHTTPError("network_error", "Could not communicate with the LexGuard API.") from None
            raw = _read_response(connection, target.path, content_type, limit, body)
            _remaining(deadline)
            decoded = decode(raw, deadline)
            _remaining(deadline)
            response.set_result(decoded)
        except Exception as exc:
            response.set_exception(exc)

    # Socket timeouts alone permit a peer to drip bytes indefinitely. Bound the
    # whole blocking exchange, including DNS, and shut down any connected socket.
    Thread(target=exchange, daemon=True).start()
    try:
        decoded = response.result(timeout=_remaining(deadline))
    except TimeoutError:
        if connection is not None:
            connection.interrupt()
        raise BenchmarkHTTPError("timeout", _TIMEOUT_MESSAGE) from None
    except BenchmarkHTTPError:
        if connection is not None:
            connection.interrupt()
        _remaining(deadline)
        raise
    _remaining(deadline)
    return decoded


class _LargeJSON:
    """Parse containers incrementally while bounding work delegated to the native decoder."""

    def __init__(self, text: str, deadline: float):
        self.text = text
        self.deadline = deadline
        self.end = len(text)

    def _space(self, index: int) -> int:
        while index < self.end:
            _remaining(self.deadline)
            limit = min(index + _JSON_CHUNK, self.end)
            index = _JSON_WHITESPACE.match(self.text, index, limit).end()
            if index < limit:
                break
        return index

    def _string(self, index: int) -> tuple[str, int]:
        chunks = []
        pieces = []
        while index < self.end:
            _remaining(self.deadline)
            limit = min(index + _JSON_CHUNK, self.end)
            end = _JSON_STRING_RUN.match(self.text, index, limit).end()
            if end > index:
                pieces.append(self.text[index:end])
            index = end
            if index < limit:
                char = self.text[index]
                if char == '"':
                    chunks.append("".join(pieces))
                    return "".join(chunks), index + 1
                if char != "\\":
                    break
                pair = _SURROGATE_PAIR.match(self.text, index)
                end = pair.end() if pair else index + (6 if self.text[index + 1:index + 2] == "u" else 2)
                pieces.append(json.loads('"' + self.text[index:end] + '"'))
                index = end
            if len(pieces) >= 256:
                chunks.append("".join(pieces))
                pieces.clear()
        raise ValueError("Invalid JSON string.")

    def _container(self, index: int, mapping: bool) -> tuple[object, int]:
        closing = "}" if mapping else "]"
        values = {} if mapping else []
        index = self._space(index)
        if self.text[index:index + 1] == closing:
            return values, index + 1
        while index < self.end:
            if mapping:
                if self.text[index:index + 1] != '"':
                    break
                key, index = self._string(index + 1)
                index = self._space(index)
                if self.text[index:index + 1] != ":":
                    break
                value, index = self._value(self._space(index + 1))
                values[key] = value
            else:
                value, index = self._value(index)
                values.append(value)
            index = self._space(index)
            delimiter = self.text[index:index + 1]
            if delimiter == closing:
                return values, index + 1
            if delimiter != ",":
                break
            index = self._space(index + 1)
        raise ValueError("Invalid JSON container.")

    def _value(self, index: int) -> tuple[object, int]:
        _remaining(self.deadline)
        char = self.text[index:index + 1]
        if char == '"':
            return self._string(index + 1)
        if char in ("{", "["):
            return self._container(index + 1, char == "{")
        for literal in _JSON_LITERALS:
            if self.text.startswith(literal, index):
                return json.loads(literal), index + len(literal)
        limit = min(index + _JSON_CHUNK, self.end)
        number = _JSON_NUMBER_RUN.match(self.text, index, limit)
        if number and (number.end() < limit or limit == self.end):
            return json.loads(number[0]), number.end()
        raise ValueError("Invalid or oversized JSON scalar.")

    def parse(self) -> object:
        value, index = self._value(self._space(0))
        if self._space(index) != self.end:
            raise ValueError("Unexpected extra JSON data.")
        return value


def _loads(data: bytes | str, deadline: float) -> object:
    if len(data) <= _JSON_CHUNK:
        return json.loads(data)
    if isinstance(data, bytes):
        data = data.decode(json.detect_encoding(data), errors="surrogatepass")
    return _LargeJSON(data, deadline).parse()


def _decode_json(data: bytes, deadline: float) -> dict[str, object]:
    try:
        decoded = _loads(data, deadline)
    except (ValueError, RecursionError):
        decoded = None
    if not isinstance(decoded, dict):
        raise BenchmarkHTTPError("invalid_response", "LexGuard returned an invalid JSON object.")
    return decoded


def _json_request(url: str, deadline: float, body: bytes | None = None) -> dict[str, object]:
    return _request(url, deadline, _MAX_RESPONSE_BYTES, "application/json", _decode_json, body)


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
        if "job_id" in job and job["job_id"] != job_id:
            raise BenchmarkHTTPError("protocol_error", "LexGuard returned a response for a different job.")
        status = job.get("status")
        if status in ("complete", "failed"):
            if status == "complete" and not isinstance(job.get("result"), dict):
                raise BenchmarkHTTPError("invalid_response", "LexGuard returned an invalid completed job result.")
            return job
        if status not in ("queued", "running"):
            raise BenchmarkHTTPError("protocol_error", "LexGuard returned an unknown job state.")
        time.sleep(min(_POLL_INTERVAL_S, _remaining(deadline)))


def _decode_progress(raw: bytes, deadline: float) -> list[dict[str, object]]:
    events = []
    data_lines = []
    for line in io.StringIO(raw.decode("utf-8-sig", errors="replace"), newline=None):
        _remaining(deadline)
        line = line.removesuffix("\n")
        if line.startswith("data:"):
            data_lines.append(line[5:].removeprefix(" "))
        elif not line and data_lines:
            try:
                event = _loads("\n".join(data_lines), deadline)
            except (ValueError, RecursionError):
                event = None
            if isinstance(event, dict):
                events.append(event)
            data_lines.clear()
    return events


def replay_progress(base_url: str, job_id: str, timeout_s: float) -> list[dict[str, object]]:
    """Read optional SSE progress after the job reaches a terminal state."""
    url = _job_url(base_url, job_id) + "/events"
    return _request(url, _deadline(timeout_s), _EVENT_LIMIT_BYTES, "text/event-stream", _decode_progress)
