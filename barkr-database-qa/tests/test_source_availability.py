import copy
import json
from pathlib import Path

import pytest

from src import db_pipeline, db_verifier
from src.input_validator import InputBatch
from src.verified_report import write_verified_report


@pytest.mark.parametrize("available,source_name", [(True, "LOCAL_INPUT"), (True, "CHECK_JSON_EXPECTED_SOURCE"), (False, "GOOGLE_CLOUD_SQL")])
def test_all_check_categories_inherit_batch_source_availability(monkeypatch, available, source_name):
    def row(category):
        return {"qa_run_id": "run", "json_id": "record-1", "record_index": 1,
                "check_category": category, "status": "PASS", "sql": None,
                "source_evidence": {"process_source_row": 20} if category == "FIELD_VALUE" else None}
    monkeypatch.setattr(db_verifier, "_load_asset_mappings", lambda *_: [])
    monkeypatch.setattr(db_verifier, "_resolve_record_context", lambda *_: (
        {"lot_processing": {"id": 1}, "auction_lot": {"id": 1}, "auction_sale": {"id": 1}}, [row("RECORD_EXISTENCE")]))
    monkeypatch.setattr(db_verifier, "_verify_asset_price_values", lambda *_: [row("FIELD_VALUE")])
    monkeypatch.setattr(db_verifier, "_verify_lookup_duplicates", lambda *_: [row("LOOKUP_DUPLICATE")])
    batch = InputBatch(Path("source.json"), ({"ID": "record-1", "asset_type": "Artwork"},), {"Artwork": 1}, available, source_name)
    result = db_verifier._verify_batches_focused(None, [batch], {}, {})
    assert len(result.rows) == 3
    for raw in result.rows:
        before = copy.deepcopy(raw)
        public = db_pipeline._format_qa_result(raw)
        assert public["source_evidence"]["original_json_available"] is available
        assert public["source_evidence"]["source_record_found"] is available
        assert public["source_evidence"]["source_mode"] == source_name
        assert public["source_locator"]["source_record_status"] == ("FOUND" if available else "NOT_AVAILABLE")
        assert raw == before
        assert raw["status"] == public["status"] == "PASS"
    assert result.rows[1]["source_evidence"]["process_source_row"] == 20


def test_mixed_batches_do_not_overwrite_other_batches_source_labels(monkeypatch):
    monkeypatch.setattr(db_verifier, "_load_asset_mappings", lambda *_: [])
    monkeypatch.setattr(db_verifier, "_resolve_record_context", lambda *_: ({}, [{"check_category": "RECORD_EXISTENCE", "status": "PASS", "sql": None}]))
    monkeypatch.setattr(db_verifier, "_verify_asset_price_values", lambda *_: [])
    monkeypatch.setattr(db_verifier, "_verify_lookup_duplicates", lambda *_: [])
    record = {"ID": "one", "asset_type": "Artwork"}
    batches = [InputBatch(Path("local.json"), (record,), {"Artwork": 1}),
               InputBatch(Path("cloud.json"), (record,), {"Artwork": 1}, False, "GOOGLE_CLOUD_SQL")]
    result = db_verifier._verify_batches_focused(None, batches, {}, {})
    assert [row["source_evidence"]["original_json_available"] for row in result.rows] == [True, False]


@pytest.mark.parametrize("available", [True, False])
def test_verified_report_preserves_real_source_availability(tmp_path, available):
    path = tmp_path / "report.json"
    write_verified_report(path, "sample.json", [{"ID": "one"}], [
        {"record_index": 1, "check_id": "EXISTS", "status": "PASS", "source_evidence": {"original_json_available": available}}
    ], {"overall_status": "PASS"})
    record = json.loads(path.read_text())["records"][0]
    expected = "FOUND" if available else "NOT_AVAILABLE"
    assert record["source_locator"]["source_record_status"] == expected
    assert record["tables"][0]["fields"][0]["source_locator"]["source_record_status"] == expected
