import copy
import json

import pytest

from src.report_status import normalize_report_statuses
from src import db_pipeline
from src.verified_report import write_verified_report


@pytest.mark.parametrize("finding", ["DUPLICATE", "QUERY_ERROR", "TYPE_ERROR", "MISSING_RECORD", "NOT_VERIFIABLE", "SKIPPED_DEPENDENCY_FAILURE", "NOT_MAPPED"])
def test_findings_are_failures_with_reason_and_no_change_to_internal_row(finding):
    row = {"status": finding, "message": "Specific explanation", "mapping_status": "NOT_APPLICABLE", "value_status": "NOT_APPLICABLE"}
    before = copy.deepcopy(row)
    result = normalize_report_statuses(row)
    assert result["status"] == "FAIL"
    assert result["reason"] == finding
    assert result["message"] == row["message"]
    assert "value_status" not in result
    assert result["value_assessment"] == "NOT_APPLICABLE"
    assert row == before
    assert normalize_report_statuses(result) == result


def test_public_result_and_summary_preserve_counts_and_source_values():
    raw = {"status": "DUPLICATE", "expected_value": {"status": "sold"}, "actual_value": {"status": "sold"}}
    result = db_pipeline._format_qa_result(raw)
    assert result["status"] == "FAIL"
    assert result["expected_value"] == {"status": "sold"}
    summary = normalize_report_statuses({"overall_status": "PARTIAL", "total_checks": 4, "status_counts": {"PASS": 2, "DUPLICATE": 1, "NOT_MAPPED": 1}})
    assert summary["overall_status"] == "FAIL"
    assert summary["status_counts"] == {"PASS": 2, "FAIL": 2}
    assert summary["failed_checks"] == 2
    assert summary["finding_counts"]["DUPLICATE"] == 1


def test_verified_report_uses_fail_instead_of_failed_and_retains_duplicate_reason(tmp_path):
    target = tmp_path / "verified.json"
    write_verified_report(target, "sample.json", [{"ID": "sample-1"}], [
        {"record_index": 1, "check_id": "DUPLICATE-MATERIAL", "check_category": "LOOKUP_DUPLICATE", "status": "DUPLICATE", "message": "Two matching rows"},
        {"record_index": 1, "check_id": "FIELD-TITLE", "status": "PASS"},
    ], {"overall_status": "FAIL"})
    report = json.loads(target.read_text(encoding="utf-8"))
    assert report["summary"]["status_counts"] == {"PASS": 1, "FAIL": 1}
    fields = report["records"][0]["tables"][0]["fields"]
    assert fields[0]["status"] == "FAIL"
    assert fields[0]["reason"] == "DUPLICATE"
    assert fields[0]["remarks"] == "Two matching rows"


def test_saved_json_csv_summary_and_query_report_agree(tmp_path, monkeypatch):
    import csv
    monkeypatch.setattr(db_pipeline, "write_verified_report_docx", lambda *_args: None)
    monkeypatch.setattr(db_pipeline, "write_notification_summary", lambda *_args: tmp_path / "notification.json")
    rows = [{"record_index": 1, "status": "PASS"}, {"record_index": 1, "status": "DUPLICATE", "message": "Duplicate lookup", "value_status": "NOT_APPLICABLE"}]
    summary = {"input_file": "sample.json", "overall_status": "FAIL", "total_checks": 2,
               "status_counts": {"PASS": 1, "DUPLICATE": 1}, "passed_checks": 1, "failed_checks": 1}
    db_pipeline._write_report_files(tmp_path, "sample", rows, summary, source_records=[{"ID": "sample-1"}])
    report = json.loads((tmp_path / "sample_qa_report.json").read_text())
    assert [row["status"] for row in report] == ["PASS", "FAIL"]
    assert report[1]["reason"] == "DUPLICATE"
    with (tmp_path / "sample_qa_report.csv").open(newline="", encoding="utf-8") as handle:
        csv_rows = list(csv.DictReader(handle))
    assert csv_rows[1]["status"] == "FAIL"
    assert csv_rows[1]["reason"] == "DUPLICATE"
    saved_summary = json.loads((tmp_path / "sample_summary.json").read_text())
    assert saved_summary["status_counts"] == {"PASS": 1, "FAIL": 1}
    query_report = json.loads((tmp_path / "sample_verification_queries.json").read_text())
    assert query_report["checks"][1]["status"] == "FAIL"


@pytest.mark.parametrize("referenced_id,source_id,status", [
    (2, 2, "PASS"),
    (0, 0, "PASS"),
    ("1a9d5df1-900a-405c-9864-4f332122ce48", "1a9d5df1-900a-405c-9864-4f332122ce48", "PASS"),
    (None, 99, "ORPHAN_FOREIGN_KEY"),
    (None, None, "PASS"),
])
def test_corresponding_id_is_resolved_target_in_json_and_csv(tmp_path, monkeypatch, referenced_id, source_id, status):
    import csv
    monkeypatch.setattr(db_pipeline, "write_verified_report_docx", lambda *_args: None)
    monkeypatch.setattr(db_pipeline, "write_notification_summary", lambda *_args: tmp_path / "notification.json")
    rows = [{
        "qa_run_id": "run-1", "json_id": "sample-1", "record_index": 1, "asset_type": "Watch",
        "check_id": "FK-CASE-MATERIAL", "check_category": "FOREIGN_KEY_RESOLUTION", "field": "case_material",
        "source_table": "WatchFeatures", "source_column": "case_material_id",
        "table": "WatchCaseMaterial", "column": "case_material", "referenced_table": "WatchCaseMaterial",
        "referenced_column": "case_material_id", "resolved_column": "case_material",
        "foreign_key_value": source_id, "referenced_record_identifier": referenced_id,
        "resolved_value": "gold" if referenced_id is not None else None, "status": status,
    }, {"record_index": 1, "json_id": "sample-1", "status": "PASS", "check_category": "FIELD_VALUE"}]
    before = copy.deepcopy(rows)
    db_pipeline._write_report_files(tmp_path, "sample", rows, {"input_file": "sample.json"}, source_records=[{"ID": "sample-1"}])
    for filename in ("sample_qa_report.json", "sample_verification_queries.json"):
        report = json.loads((tmp_path / filename).read_text())
        checks = report if isinstance(report, list) else report["checks"]
        assert checks[0]["corresponding_id_number"] == referenced_id
        assert "corresponding_id_number" not in checks[1]
        assert checks[0]["status"] == ("PASS" if status == "PASS" else "FAIL")
    verified = json.loads((tmp_path / "sample_verified_report.json").read_text())
    checks = [check for table in verified["records"][0]["tables"] for check in table["fields"]]
    assert checks[0]["corresponding_id_number"] == referenced_id
    assert "corresponding_id_number" not in checks[1]
    with (tmp_path / "sample_qa_report.csv").open(newline="", encoding="utf-8") as handle:
        csv_rows = list(csv.DictReader(handle))
    assert csv_rows[0]["corresponding_id_number"] == ("" if referenced_id is None else str(referenced_id))
    assert csv_rows[1]["corresponding_id_number"] == ""
    assert rows == before
