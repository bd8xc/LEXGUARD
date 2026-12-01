"""Portable benchmark inputs and result records."""

import hashlib
import ipaddress
import json
import re
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from urllib.parse import urlsplit


# Public numeric inputs for POST /api/contracts/text.
_LE_RANGES = {
    "deal_size": (50_000, 5_000_000),
    "liability_cap": (0, 1),
    "auto_renewal": (0, 1),
    "jurisdiction_risk": (1, 10),
    "indemnification_clause": (0, 1),
    "dispute_history": (0, 1),
    "governing_law_clarity": (1, 5),
}

_METADATA_PATTERNS = {
    "timestamp_utc": r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)",
    "revision": r"[0-9a-fA-F]{7,64}",
    "python_version": r"[0-9][A-Za-z0-9.]{0,31}",
    "coi_fixture_version": r"v?\d{1,8}(?:\.\d{1,8}){0,2}|[0-9a-f]{7,40}",
    "contract_sha256": r"[0-9a-f]{64}",
}

_LEGACY_SK_TOKEN = r"sk-(?:(?=[a-z0-9]{16})(?=[a-z]*[0-9])[a-z0-9]+|[a-z0-9]{48})"
_IDENTIFIER_CREDENTIAL = re.compile(
    r"(?:^|[._-])(?:gh[pousr]_|github_pat_|gsk_|sk-(?:proj|svcacct)-|api[-_]?key[-_])[a-z0-9]"
    rf"|(?:^|[._-]){_LEGACY_SK_TOKEN}(?=[._-]|$)",
    re.IGNORECASE,
)
_HOST_CREDENTIAL = re.compile(
    rf"(?:^|[.-])(?:sk-(?:proj|svcacct)-[a-z0-9-]+|{_LEGACY_SK_TOKEN}|api-?key-[a-z0-9-]+)(?=[.-]|$)",
    re.IGNORECASE,
)
# URL parsing folds hostname case, so a base64 decode there loses information.
# Match the encoded opening brace and the invariant base64 characters of a
# quoted "alg" or "typ" at each of its three possible byte alignments.
# The payload and signature are opaque base64url segments.
_COMPACT_JWT = re.compile(
    r"(?:^|[._-])(?=e[w-z])(?=[a-z0-9_-]*(?:ImFsZy|JhbGci|iYWxnI|InR5cC|J0eXAi|idHlwI))"
    r"[a-z0-9_-]+\.[a-z0-9_-]+\.[a-z0-9_-]+(?=\.|$)",
    re.IGNORECASE | re.ASCII,
)
_DNS_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_AGENTS = {"cr", "cl", "coi", "le"}
_AGENT_STATUSES = {"complete", "incomplete", "unavailable", "skipped", "unknown"}
_FAILURE_CATEGORIES = {
    "dry_run", "http_error", "invalid_response", "job_failed", "network_error",
    "protocol_error", "submission_failed", "timeout", "unavailable", "unknown",
}
_METADATA_CODES = {
    "platform": {"windows", "linux", "darwin", "freebsd", "openbsd", "netbsd"},
    "provider": {"ollama", "groq", "openai_compatible"},
}


def _hostname(value: str) -> str | None:
    if len(value.rstrip(".")) <= 253 and re.fullmatch(rf"{_DNS_LABEL}(?:\.{_DNS_LABEL})*\.?", value):
        if _HOST_CREDENTIAL.search(value) or _COMPACT_JWT.search(value):
            return None
        return value.lower()
    try:
        address = ipaddress.IPv6Address(value)
    except ValueError:
        return None
    return str(address) if address.scope_id is None else None


def sanitize_api_host(base_url: str) -> str | None:
    """Return just the HTTP(S) hostname for results metadata."""
    try:
        url = urlsplit(base_url)
        if url.scheme in {"http", "https"} and url.hostname:
            return _hostname(url.hostname)
    except ValueError:
        pass
    return None


def contract_sha256(path: Path) -> str:
    """Hash the UTF-8 contract text with newline normalization across platforms."""
    return hashlib.sha256(path.read_text(encoding="utf-8").encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class BenchmarkProfile:
    """Use a short ID for name and a display label for text with spaces.

    Names start with an ASCII letter or digit and may also contain dots,
    underscores, and hyphens, up to 64 characters total.
    """

    name: str
    label: str
    base_url: str

    def __post_init__(self) -> None:
        _require_identifier(self.name, "name")
        _require_text(self.label, "label")
        _require_text(self.base_url, "base_url")
        try:
            url = urlsplit(self.base_url)
            port = url.port
        except ValueError:
            raise ValueError("base_url must be a valid HTTP(S) API URL") from None
        if (
            not sanitize_api_host(self.base_url)
            or re.search(r"[\s\\\x00-\x1f\x7f]", self.base_url)
            or url.username is not None
            or port == 0
            or "?" in self.base_url
            or "#" in self.base_url
        ):
            raise ValueError("base_url must be an HTTP(S) API URL without credentials, query or fragment")


@dataclass(frozen=True)
class CorpusCase:
    case_id: str
    path: str
    client_entity: str
    counterparty_entity: str
    additional_entities: list[str]
    le_features: dict[str, float]
    clause_deviation_score: float

    def __post_init__(self) -> None:
        _require_identifier(self.case_id, "case_id")
        for name in ("path", "client_entity", "counterparty_entity"):
            _require_text(getattr(self, name), name)
        if not isinstance(self.additional_entities, list) or len(self.additional_entities) > 13:
            raise ValueError("additional_entities must be a list of at most 13 names")
        for name in self.additional_entities:
            _require_text(name, "additional_entities")
        if not isinstance(self.le_features, dict) or self.le_features.keys() != _LE_RANGES.keys():
            raise ValueError("le_features must contain all seven API features")
        for name, (minimum, maximum) in _LE_RANGES.items():
            _require_number(self.le_features[name], f"le_features.{name}", minimum, maximum)
        _require_number(self.clause_deviation_score, "clause_deviation_score", 0, 1)


@dataclass(frozen=True)
class Observation:
    """A result using a runner ID, a corpus ID, and a BenchmarkProfile name."""

    run_id: str
    profile: str
    case_id: str
    warmup: bool
    completed: bool
    total_ms: float | None
    input_chars: int
    clause_count: int | None
    stage_ms: dict[str, float]
    agent_statuses: dict[str, str]
    failure_category: str | None
    metadata: dict[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("run_id", "case_id", "profile"):
            _require_identifier(getattr(self, name), name)
        for name in ("warmup", "completed"):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a boolean")
        _require_count(self.input_chars, "input_chars")
        if self.clause_count is not None:
            _require_count(self.clause_count, "clause_count")
        if self.completed or self.total_ms is not None:
            _require_duration(self.total_ms, "total_ms")
        for name in ("stage_ms", "agent_statuses", "metadata"):
            if not isinstance(getattr(self, name), dict):
                raise ValueError(f"{name} must be an object")

        for name, duration in self.stage_ms.items():
            _require_identifier(name, "stage_ms stage name")
            _require_duration(duration, "stage_ms")
        statuses = {}
        for name, status in self.agent_statuses.items():
            agent = _known_code(name, _AGENTS)
            if agent is not None:
                statuses[agent] = _known_code(status, _AGENT_STATUSES) or "unknown"
        object.__setattr__(self, "stage_ms", self.stage_ms.copy())
        object.__setattr__(self, "agent_statuses", statuses)
        if self.failure_category is not None:
            category = _known_code(self.failure_category, _FAILURE_CATEGORIES)
            object.__setattr__(self, "failure_category", category or "unknown")
        object.__setattr__(self, "metadata", _sanitize_metadata(self.metadata))

    def to_json(self) -> str:
        """Serialize the record as JSON, with unavailable measurements as null."""
        # Revalidate mutable dictionaries before they cross the export boundary.
        return json.dumps(asdict(replace(self)), allow_nan=False)

    @classmethod
    def from_json(cls, payload: str) -> "Observation":
        record = json.loads(payload)
        if not isinstance(record, dict):
            raise ValueError("Observation must be a JSON object")
        try:
            return cls(**record)
        except TypeError:
            raise ValueError("Observation has missing or unsupported fields") from None


def _known_code(value: object, allowed: set[str]) -> str | None:
    if isinstance(value, str):
        code = value.strip().lower()
        if code in allowed:
            return code
    return None


def _sanitize_metadata(metadata: dict[str, object]) -> dict[str, object]:
    safe: dict[str, object] = {}
    # The URL is consumed here so result records carry only the hostname.
    api_url = metadata.get("api_url")
    api_host = metadata.get("api_host")
    host = sanitize_api_host(api_url) if isinstance(api_url, str) else None
    if host is None and isinstance(api_host, str):
        host = _hostname(api_host)
    if host is not None:
        safe["api_host"] = host
    for name, pattern in _METADATA_PATTERNS.items():
        value = metadata.get(name)
        if isinstance(value, str) and re.fullmatch(pattern, value):
            safe[name] = value
    # Provider and platform are controlled codes. Free-form model names have
    # no trusted source in a serialized observation.
    for name, allowed in _METADATA_CODES.items():
        code = _known_code(metadata.get(name), allowed)
        if code is not None:
            safe[name] = code
    repetition = metadata.get("repetition")
    if type(repetition) is int and repetition >= 0:
        safe["repetition"] = repetition
    graph_ready = metadata.get("graph_ready")
    if isinstance(graph_ready, bool):
        safe["graph_ready"] = graph_ready
    return safe


def _require_count(value: object, name: str) -> None:
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")


def _require_identifier(value: object, name: str) -> None:
    if (
        not isinstance(value, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", value)
        or _IDENTIFIER_CREDENTIAL.search(value)
        or _COMPACT_JWT.search(value)
    ):
        raise ValueError(f"{name} must be a short benchmark identifier")


def _require_duration(value: object, name: str) -> None:
    if type(value) not in (int, float) or not 0 <= value < float("inf"):
        raise ValueError(f"{name} must be a finite, non-negative number")


def _require_text(value: object, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


def _require_number(value: object, name: str, minimum: float, maximum: float) -> None:
    if type(value) not in (int, float) or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be a number between {minimum} and {maximum}")


def _manifest_row(value: object, model: type[CorpusCase] | type[BenchmarkProfile]) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{model.__name__} must be an object")
    expected = {item.name for item in fields(model)}
    missing = expected - value.keys()
    if missing:
        raise ValueError(f"{model.__name__} missing fields: {', '.join(sorted(missing))}")
    if value.keys() - expected:
        raise ValueError(f"{model.__name__} contains unsupported fields")
    return value


def load_manifest(path: Path) -> tuple[list[CorpusCase], list[BenchmarkProfile]]:
    """Load a corpus and resolve its portable case paths relative to the manifest."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("manifest must be an object")
    for section in ("cases", "profiles"):
        if not isinstance(data.get(section), list) or not data[section]:
            raise ValueError(f"manifest {section} must be a non-empty list")

    root = path.resolve().parent
    cases = []
    for row in data["cases"]:
        case = CorpusCase(**_manifest_row(row, CorpusCase))
        relative = Path(case.path)
        resolved = (root / relative).resolve()
        if relative.anchor or not resolved.is_relative_to(root) or not resolved.is_file():
            raise ValueError(f"case {case.case_id!r} must reference an existing file within the corpus")
        cases.append(CorpusCase(**{**row, "path": str(resolved)}))
    profiles = [BenchmarkProfile(**_manifest_row(row, BenchmarkProfile)) for row in data["profiles"]]
    if len({case.case_id for case in cases}) != len(cases):
        raise ValueError("manifest case_id values must be unique")
    if len({profile.name for profile in profiles}) != len(profiles):
        raise ValueError("manifest profile names must be unique")
    return cases, profiles
