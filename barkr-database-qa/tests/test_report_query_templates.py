import copy
import csv
import json

from src import db_pipeline


SQL = 'SELECT * FROM "SaleEvent" WHERE "sale_event_id" = %s;'


def _row(json_id, sale_id, check_id, status="PASS"):
    return {
        "json_id": json_id, "record_index": 1, "asset_type": "Artwork", "field": "sale_title",
        "check_id": check_id, "check_category": "FIELD_VALUE", "table": "SaleEvent", "column": "sale_title",
        "expected": "Expected sale", "actual": "Expected sale" if status == "PASS" else "Different sale",
        "status": status, "sql_template_id": check_id.lower(), "sql": SQL,
        "sql_readable": SQL.replace('"', ""), "query_parameters": {"sale_event_id": sale_id},
    }


def _summary(rows):
    return {
        "input_file": "sample.json", "total_checks": len(rows), "overall_status": "FAIL",
        "verification_queries": [
            {"query_id": row["sql_template_id"], "sql": row["sql"], "asset_type": row["asset_type"],
             "parameters": list(row["query_parameters"]), "executions": [
                 {"sequence": 1, "json_id": row["json_id"], "check_id": row["check_id"],
                  "parameters": row["query_parameters"], "status": row["status"]}
             ]}
            for row in rows
        ],
    }


def test_same_sql_for_different_sales_has_one_template_and_retains_both_results():
    rows = [_row("listing-1", "sale-1", "CHECK-TITLE"), _row("listing-2", "sale-2", "CHECK-NAME", "FAIL")]
    summary = _summary(rows)
    before = copy.deepcopy((rows, summary))
    report = db_pipeline._build_query_verification_report(summary, rows)
    assert len(report["query_templates"]) == 1
    template_id = report["query_templates"][0]["query_id"]
    assert report["query_templates"][0]["sql"] == SQL
    assert [check["sql_template_id"] for check in report["checks"]] == [template_id, template_id]
    assert [check["status"] for check in report["checks"]] == ["PASS", "FAIL"]
    assert [check["query"]["parameters"] for check in report["record_checks"]] == [
        {"sale_event_id": "sale-1"}, {"sale_event_id": "sale-2"}]
    assert [check["comparison"]["status"] for check in report["record_checks"]] == ["PASS", "FAIL"]
    assert report["record_checks"][1]["actual_result"] == {"sale_title": "Different sale"}
    for check in report["checks"] + [item["query"] for item in report["record_checks"]]:
        assert "sql" not in check and "sql_readable" not in check
    assert (rows, summary) == before


def test_same_template_name_with_different_sql_keeps_distinct_unambiguous_references():
    rows = [_row("listing-1", "sale-1", "CHECK-TITLE"), _row("listing-2", "sale-2", "CHECK-TITLE")]
    rows[1]["sql"] = 'SELECT * FROM "SaleEvent" WHERE "sale_id" = %s;'
    report = db_pipeline._build_query_verification_report(_summary(rows), rows)
    templates = {item["query_id"]: item["sql"] for item in report["query_templates"]}
    assert len(templates) == 2
    for original, check, record_check in zip(rows, report["checks"], report["record_checks"]):
        assert templates[check["sql_template_id"]] == original["sql"]
        assert templates[record_check["query"]["query_id"]] == original["sql"]


def test_rows_without_a_verifier_catalog_still_get_resolvable_templates():
    rows = [_row("listing-1", "sale-1", "CHECK-TITLE"), {"json_id": "listing-2", "status": "MISSING_RECORD"}]
    report = db_pipeline._build_query_verification_report({}, rows)
    assert len(report["query_templates"]) == 1
    assert report["checks"][0]["sql_template_id"] == report["query_templates"][0]["query_id"]
    assert report["checks"][1]["status"] == "FAIL"
    assert "sql_template_id" not in report["checks"][1]


def test_written_bundle_stores_sql_only_in_template_catalog(tmp_path, monkeypatch):
    rows = [_row("listing-1", "sale-1", "CHECK-TITLE"), _row("listing-2", "sale-2", "CHECK-TITLE", "FAIL")]
    summary = _summary(rows)
    before = copy.deepcopy((rows, summary))
    monkeypatch.setattr(db_pipeline, "write_verified_report_docx", lambda *_args: None)
    monkeypatch.setattr(db_pipeline, "write_notification_summary", lambda *_args: tmp_path / "notification.json")
    db_pipeline._write_report_files(tmp_path, "sample", rows, summary, source_records=[{"ID": "listing-1"}])
    report = json.loads((tmp_path / "sample_verification_queries.json").read_text())
    assert len(report["query_templates"]) == 1
    qa_rows = json.loads((tmp_path / "sample_qa_report.json").read_text())
    assert [row["status"] for row in qa_rows] == ["PASS", "FAIL"]
    assert all("sql" not in row and "sql_readable" not in row for row in qa_rows)
    saved_summary = json.loads((tmp_path / "sample_summary.json").read_text())
    assert "verification_queries" not in saved_summary
    assert saved_summary["verification_queries_file"] == "sample_verification_queries.json"
    assert saved_summary["unique_query_templates"] == 1
    with (tmp_path / "sample_qa_report.csv").open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        assert {"sql", "sql_readable", "qa_run_id", "qa_result_id", "check_id", "check_category", "field",
                "source_table", "source_column", "referenced_table", "referenced_column", "resolved_column"}.isdisjoint(reader.fieldnames)
        csv_rows = list(reader)
    assert len(csv_rows) == 2
    assert [json.loads(row["query_parameters"]) for row in csv_rows] == [{"sale_event_id": "sale-1"}, {"sale_event_id": "sale-2"}]
    assert [row["status"] for row in csv_rows] == ["PASS", "FAIL"]
    assert (rows, summary) == before
