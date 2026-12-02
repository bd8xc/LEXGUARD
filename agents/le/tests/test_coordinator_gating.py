from agents.contract_coordinator import LE_FEATURES, _run_le


def test_le_reports_coi_and_input_blockers_together():
    result = _run_le(
        {"le_features": {}, "clause_deviation_score": None},
        {
            "status": "unknown",
            "report": {
                "conflict_flag": None,
                "skipped_reason": "entity_resolution_failed",
            },
        },
    )

    assert result["status"] == "skipped"
    assert "entity_resolution_failed" in result["reason"]
    assert all(name in result["reason"] for name in LE_FEATURES)
    assert "clause_deviation_score" in result["reason"]


def test_le_reports_missing_inputs_after_complete_coi():
    result = _run_le(
        {"le_features": {}, "clause_deviation_score": None},
        {"status": "complete", "report": {"conflict_flag": 0}},
    )

    assert result["status"] == "skipped"
    assert "COI" not in result["reason"]
    assert all(name in result["reason"] for name in LE_FEATURES)
    assert "clause_deviation_score" in result["reason"]
