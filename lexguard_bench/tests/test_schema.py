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
