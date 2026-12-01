"""Portable benchmark inputs and result records."""

import hashlib
import ipaddress
import json
import re
from dataclasses import asdict, dataclass, field, fields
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
    "platform": r"[A-Za-z0-9][A-Za-z0-9 ._()+-]{0,127}",
    "provider": r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}",
    "model": r"[A-Za-z0-9][A-Za-z0-9._/: -]{0,127}",
    "coi_fixture_version": r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}",
    "contract_sha256": r"[0-9a-f]{64}",
}


def _hostname(value: str) -> str | None:
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", value):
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
    name: str
    label: str
    base_url: str

    def __post_init__(self) -> None:
        _require_text(self.name, "name")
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
        for name in ("case_id", "path", "client_entity", "counterparty_entity"):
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
        object.__setattr__(self, "metadata", _sanitize_metadata(self.metadata))

    def to_json(self) -> str:
        """Serialize the record as JSON, with unavailable measurements as null."""
        record = asdict(self)
        record["metadata"] = _sanitize_metadata(self.metadata)
        return json.dumps(record, allow_nan=False)

    @classmethod
    def from_json(cls, payload: str) -> "Observation":
        return cls(**json.loads(payload))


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
        if isinstance(value, str) and "://" not in value and re.fullmatch(pattern, value):
            safe[name] = value
    repetition = metadata.get("repetition")
    if type(repetition) is int and repetition >= 0:
        safe["repetition"] = repetition
    graph_ready = metadata.get("graph_ready")
    if isinstance(graph_ready, bool):
        safe["graph_ready"] = graph_ready
    return safe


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
