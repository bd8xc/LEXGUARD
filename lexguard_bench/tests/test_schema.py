import json
import re
import shutil
from pathlib import Path

import pytest

from lexguard_bench.schema import (
    BenchmarkProfile,
    CorpusCase,
    Observation,
    contract_sha256,
    load_manifest,
    sanitize_api_host,
)


CORPUS = Path(__file__).resolve().parents[1] / "corpus"
LE_FEATURES = {
    "deal_size",
    "liability_cap",
    "auto_renewal",
    "jurisdiction_risk",
    "indemnification_clause",
    "dispute_history",
    "governing_law_clarity",
}


def test_load_bundled_manifest():
    cases, profiles = load_manifest(CORPUS / "manifest.json")
    assert all(isinstance(profile, BenchmarkProfile) for profile in profiles)
    assert [profile.name for profile in profiles] == ["ollama-cpu", "ollama-gpu", "groq"]
    assert all(isinstance(case, CorpusCase) for case in cases)
    assert [(case.client_entity, case.counterparty_entity) for case in cases] == [
        ("Alpha Org", "Alpha Labs"),
        (
            "Asterion Data Systems Private Limited",
            "Blackthorn Strategic Services Private Limited",
        ),
    ]
    texts = [Path(case.path).read_text(encoding="utf-8") for case in cases]
    assert 40 <= len(texts[0]) < len(texts[1]) <= 120_000
    counts = [len(re.findall(r"^\d+\. ", text, re.MULTILINE)) for text in texts]
    assert counts == [3, 7]
    assert all(case.le_features.keys() == LE_FEATURES for case in cases)


@pytest.mark.parametrize(
    ("section", "field"),
    [
        ("profiles", "name"),
        ("profiles", "label"),
        ("profiles", "base_url"),
        ("cases", "case_id"),
        ("cases", "path"),
        ("cases", "client_entity"),
        ("cases", "counterparty_entity"),
        ("cases", "additional_entities"),
        ("cases", "le_features"),
        ("cases", "clause_deviation_score"),
    ],
)
def test_manifest_requires_fields(tmp_path, section, field):
    data = json.loads((CORPUS / "manifest.json").read_text(encoding="utf-8"))
    for contract in CORPUS.glob("*.txt"):
        shutil.copyfile(contract, tmp_path / contract.name)
    del data[section][0][field]
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match=field):
        load_manifest(manifest)


def test_manifest_rejects_incomplete_le_inputs(tmp_path):
    data = json.loads((CORPUS / "manifest.json").read_text(encoding="utf-8"))
    del data["cases"][0]["le_features"]["deal_size"]
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="le_features"):
        load_manifest(manifest)


@pytest.mark.parametrize("line_ending", [b"\n", b"\r\n"])
def test_contract_sha256_is_stable_across_checkouts(tmp_path, line_ending):
    path = tmp_path / "contract.txt"
    path.write_bytes(b"abc" + line_ending)
    assert contract_sha256(path) == (
        "edeaaff3f1774ad2888673770c6d64097e391bc362d7d6fb34982ddf0efd18cb"
    )


@pytest.mark.parametrize(
    ("base_url", "host"),
    [
        ("https://demo:placeholder@BENCH.EXAMPLE:8443/api?key=placeholder#fragment", "bench.example"),
        ("http://[::1]:8000", "::1"),
    ],
)
def test_api_host_omits_url_details(base_url, host):
    assert sanitize_api_host(base_url) == host


@pytest.mark.parametrize(
    "base_url",
    [
        "http://demo:placeholder@localhost:8000",
        "http://localhost:8000/?key=placeholder",
        "http://localhost:8000/#placeholder",
        "localhost:8000",
    ],
)
def test_profile_rejects_unsafe_base_urls(base_url):
    with pytest.raises(ValueError, match="base_url") as error:
        BenchmarkProfile("ollama-cpu", "Ollama CPU", base_url)
    assert "placeholder" not in str(error.value)


def test_observation_json_round_trip():
    observation = Observation(
        run_id="run-1",
        profile="ollama-cpu",
        case_id="alpha",
        warmup=False,
        completed=True,
        total_ms=125.5,
        input_chars=416,
        clause_count=3,
        stage_ms={"cr": 100.0},
        agent_statuses={"cr": "complete", "coi": "unavailable"},
        failure_category=None,
        metadata={
            "api_url": "https://demo:placeholder@bench.example:8443/api?key=placeholder",
            "contract_sha256": "edeaaff3f1774ad2888673770c6d64097e391bc362d7d6fb34982ddf0efd18cb",
            "contract_text": "Reserved synthetic contract body",
            "api_key": "placeholder-secret",
            "error": {"body": "Reserved synthetic contract body"},
            "repetition": 2,
        },
    )
    encoded = observation.to_json()
    assert json.loads(encoded)["metadata"] == {
        "api_host": "bench.example",
        "contract_sha256": "edeaaff3f1774ad2888673770c6d64097e391bc362d7d6fb34982ddf0efd18cb",
        "repetition": 2,
    }
    assert "Reserved synthetic contract body" not in encoded
    assert "placeholder" not in encoded
    assert Observation.from_json(encoded) == observation


def test_unavailable_observation_preserves_null_measurements():
    observation = Observation(
        run_id="run-1",
        profile="groq",
        case_id="beta",
        warmup=True,
        completed=False,
        total_ms=None,
        input_chars=1500,
        clause_count=None,
        stage_ms={},
        agent_statuses={},
        failure_category="unavailable",
    )
    assert Observation.from_json(observation.to_json()) == observation
    assert json.loads(observation.to_json())["total_ms"] is None


@pytest.fixture
def observation_record():
    return {
        "run_id": "run-1",
        "profile": "ollama-cpu",
        "case_id": "alpha",
        "warmup": False,
        "completed": True,
        "total_ms": 100,
        "input_chars": 700,
        "clause_count": 4,
        "stage_ms": {"cr": 80},
        "agent_statuses": {"cr": "complete"},
        "failure_category": None,
        "metadata": {},
    }


def test_observation_drops_sensitive_values_from_known_and_unknown_fields(observation_record):
    contract = "Reserved synthetic contract body"
    key = "gsk_SyntheticProbeKey123"
    url = "https://demo:credential-probe@bench.example:8443/path?key=query-probe"
    observation_record.update(
        completed=False,
        failure_category={"message": url, "body": contract},
        agent_statuses={"cr": contract, "cl": {"detail": key}, "COI": " Unavailable ", key: "complete"},
        metadata={"provider": contract, "model": key, "platform": contract, "api_url": url},
    )
    observation = Observation.from_json(json.dumps(observation_record))
    encoded = observation.to_json()
    for probe in (contract, key, url, "credential-probe", "query-probe"):
        assert probe not in encoded
    parsed = json.loads(encoded)
    assert parsed["agent_statuses"] == {"cr": "unknown", "cl": "unknown", "coi": "unavailable"}
    assert parsed["failure_category"] == "unknown"
    assert parsed["stage_ms"] == {"cr": 80}
    assert parsed["metadata"] == {"api_host": "bench.example"}


def test_observation_preserves_controlled_labels_and_failure_code(observation_record):
    observation_record.update(
        completed=False,
        failure_category=" TIMEOUT ",
        metadata={"provider": "Ollama", "platform": "Windows", "coi_fixture_version": "v1"},
    )
    parsed = json.loads(Observation(**observation_record).to_json())
    assert parsed["failure_category"] == "timeout"
    assert parsed["metadata"] == {"provider": "ollama", "platform": "windows", "coi_fixture_version": "v1"}


def test_observation_export_rechecks_mutable_maps(observation_record):
    observation = Observation(**observation_record)
    observation.agent_statuses["cr"] = "raw probe error body"
    observation.metadata["model"] = "gsk_SyntheticProbeKey123"
    encoded = observation.to_json()
    assert "raw probe error body" not in encoded
    assert "gsk_SyntheticProbeKey123" not in encoded


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("run_id", "https://demo:credential-probe@bench.example"),
        ("run_id", "gsk_SyntheticProbeKey123"),
        ("run_id", "api_key_SyntheticProbe123"),
        ("run_id", "run-SK-proj-SyntheticProbe123"),
        ("run_id", "ghp_SyntheticProbeToken123"),
        ("run_id", "run-github_pat_SyntheticProbeToken123"),
        ("run_id", "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signature"),
        ("profile", "gsk_SyntheticProbeKey123"),
        ("case_id", "Reserved synthetic contract body"),
        ("case_id", "sk-proj-SyntheticProbeKey123"),
    ],
)
def test_observation_rejects_unsafe_identifiers(observation_record, field, value):
    observation_record[field] = value
    with pytest.raises(ValueError, match=field) as error:
        Observation(**observation_record)
    assert value not in str(error.value)


@pytest.mark.parametrize(
    "metadata",
    [
        {"api_host": "sk-SyntheticProbe123"},
        {"api_host": "sk-SyntheticProbe123.bench.example"},
        {"api_url": "https://SK-SyntheticProbe123.bench.example:8443"},
    ],
)
def test_observation_omits_credential_shaped_api_hosts(observation_record, metadata):
    observation_record["metadata"] = metadata
    encoded = Observation(**observation_record).to_json()
    assert "syntheticprobe123" not in encoded.lower()
    assert "api_host" not in json.loads(encoded)["metadata"]


@pytest.mark.parametrize("field", ["api_host", "api_url"])
def test_observation_omits_jwt_shaped_api_hosts(observation_record, field):
    token = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJwcm9iZSJ9.SyntheticSignature123"
    observation_record["metadata"] = {field: token if field == "api_host" else f"https://{token}:8443"}
    observation = Observation(**observation_record)
    assert observation.metadata == {}
    assert token.lower() not in observation.to_json().lower()


# Encodes {"kid":"k","alg":"HS256"} and a JSON payload with a leading space.
_JWT_PROBE = "eyJraWQiOiJrIiwiYWxnIjoiSFMyNTYifQ.IHsiYSI6MX0.c2ln"


@pytest.mark.parametrize("value", [
    _JWT_PROBE,
    "run-" + _JWT_PROBE,
    "run-sk-" + "a" * 48,
    "run-sk-" + "Ab12" * 8,
])
def test_rejects_embedded_or_reordered_credentials_in_run_id(observation_record, value):
    assert len(value) <= 64
    observation_record["run_id"] = value
    with pytest.raises(ValueError, match="run_id") as error:
        Observation.from_json(json.dumps(observation_record))
    assert value not in str(error.value)


@pytest.mark.parametrize("field", ["api_host", "api_url"])
@pytest.mark.parametrize("host", [
    _JWT_PROBE,
    "run-" + _JWT_PROBE + ".example",
    _JWT_PROBE.lower(),
    "bench-sk-proj-SyntheticProbe123.example",
])
def test_omits_embedded_or_reordered_credentials_in_host(observation_record, host, field):
    observation_record["metadata"] = {field: host if field == "api_host" else f"https://{host}:8443/api"}
    record = Observation.from_json(json.dumps(observation_record))
    assert json.loads(record.to_json())["metadata"] == {}


@pytest.mark.parametrize("field", ["api_host", "api_url"])
def test_preserves_ordinary_prefixed_and_dotted_names(observation_record, field):
    host = "bench-sk-bratislava.eyjlab.example"
    observation_record.update(run_id="run-sk-bratislava.v2", metadata={
        field: host.upper() if field == "api_host" else f"https://{host.upper()}/api",
    })
    record = Observation.from_json(json.dumps(observation_record))
    exported = json.loads(record.to_json())
    assert exported["run_id"] == "run-sk-bratislava.v2"
    assert exported["metadata"] == {"api_host": host}


def test_observation_preserves_sk_segments_in_ids_and_hosts(observation_record):
    host = "bench-sk-bratislava.example"
    observation_record.update(
        run_id="run-sk-bratislava",
        metadata={"api_url": f"https://{host}:8443"},
    )
    observation = Observation.from_json(Observation(**observation_record).to_json())
    assert observation.run_id == "run-sk-bratislava"
    assert observation.metadata["api_host"] == host
    assert sanitize_api_host("https://eyjlab.example.com") == "eyjlab.example.com"
    assert sanitize_api_host("https://sk-centraleuropebenchmark.example") == "sk-centraleuropebenchmark.example"


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "::1", "bench-api.example"])
def test_observation_preserves_benchmark_ids_and_api_hosts(observation_record, host):
    observation_record.update(run_id="run_2026-12-01T010203Z", metadata={"api_host": host})
    observation = Observation.from_json(Observation(**observation_record).to_json())
    assert observation.run_id == "run_2026-12-01T010203Z"
    assert observation.metadata["api_host"] == host


def test_observation_accepts_custom_benchmark_profile(observation_record):
    profile = BenchmarkProfile("custom-sk-bratislava", "Custom GPU Lab", "http://bench-api.example")
    observation_record["profile"] = profile.name
    observation = Observation.from_json(Observation(**observation_record).to_json())
    assert observation.profile == profile.name


def test_profile_name_and_observation_use_same_identifier_format(observation_record):
    with pytest.raises(ValueError, match="name"):
        BenchmarkProfile("Custom GPU Lab", "Custom GPU Lab", "http://bench-api.example")
    observation_record["profile"] = "Custom GPU Lab"
    with pytest.raises(ValueError, match="profile"):
        Observation(**observation_record)


def test_observation_preserves_custom_stage_timings(observation_record):
    observation_record["stage_ms"] = {"cr": 80, "queue_wait": 0, "server.report": 12.5}
    observation = Observation.from_json(Observation(**observation_record).to_json())
    assert observation.stage_ms == {"cr": 80, "queue_wait": 0, "server.report": 12.5}


@pytest.mark.parametrize("stage_name", ["", "raw probe error body", "gsk_SyntheticProbeKey123"])
def test_observation_rejects_unsafe_stage_names(observation_record, stage_name):
    observation_record["stage_ms"] = {stage_name: 80}
    with pytest.raises(ValueError, match="stage_ms") as error:
        Observation(**observation_record)
    assert stage_name == "" or stage_name not in str(error.value)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("warmup", "false"),
        ("completed", 1),
        ("input_chars", "700"),
        ("input_chars", -1),
        ("input_chars", True),
        ("clause_count", 4.5),
        ("clause_count", -1),
        ("total_ms", None),
        ("total_ms", "100"),
        ("total_ms", -1),
        ("total_ms", float("inf")),
        ("total_ms", float("nan")),
        ("stage_ms", ["cr", 80]),
        ("stage_ms", {"cr": "80"}),
        ("stage_ms", {"cr": -1}),
        ("stage_ms", {"cr": True}),
        ("stage_ms", {"cr": float("inf")}),
        ("agent_statuses", []),
        ("metadata", []),
    ],
)
def test_observation_rejects_malformed_payload(observation_record, field, value):
    observation_record[field] = value
    with pytest.raises(ValueError, match=field):
        Observation.from_json(json.dumps(observation_record))


def test_observation_rejects_invalid_duration_at_construction(observation_record):
    observation_record["stage_ms"] = {"cr": "80"}
    with pytest.raises(ValueError, match="stage_ms"):
        Observation(**observation_record)


def test_observation_rejects_non_object_json():
    with pytest.raises(ValueError, match="object"):
        Observation.from_json("[]")
