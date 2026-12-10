import copy
import csv
import json
from collections import Counter
from pathlib import Path

import pytest

from src import asset_report_groups, db_pipeline
from src.input_validator import InputBatch


def setup_reports(tmp_path, monkeypatch):
    monkeypatch.setattr(db_pipeline, "write_verified_report_docx", lambda *_: None)
    monkeypatch.setattr(asset_report_groups, "write_verified_report_docx", lambda output, _: output.write_bytes(b"docx"))
    monkeypatch.setattr(db_pipeline, "write_notification_summary", lambda *_: tmp_path / "notification.json")
    records = [{"ID": name, "asset_type": asset} for name, asset in (("art-1", "Artwork"), ("watch-1", "Watch"), ("art-2", "Artwork"))]
    rows = []
    for index, record in enumerate(records, 1):
        rows.append({"json_id": record["ID"], "asset_type": record["asset_type"], "record_index": index,
                     "source_file": "mixed.json", "check_id": "FIELD-TITLE", "check_category": "FIELD_VALUE",
                     "table": "AssetListing", "field": "title", "column": "title", "status": "PASS",
                     "sql": 'SELECT "title" FROM "AssetListing" WHERE "json_id" = %s',
                     "query_parameters": {"json_id": record["ID"]},
                     "source_evidence": {"original_json_available": False},
                     "actual_value": {"status": "sold"}})
    rows.append(dict(rows[1], check_id="DUPLICATE-WATCH", status="DUPLICATE", message="Duplicate watch", table="WatchFeatures"))
    executions = [{"json_id": row["json_id"], "check_id": row["check_id"], "parameters": row["query_parameters"], "sequence": i}
                  for i, row in enumerate(rows, 1)]
    summary = {"input_file": "mixed.json", "total_records": 3, "total_checks": 4, "status_counts": {"PASS": 3, "DUPLICATE": 1},
               "overall_status": "FAIL", "asset_type_counts": {"Artwork": 2, "Watch": 1},
               "verification_queries": [{"query_id": "title", "sql": rows[0]["sql"], "executions": executions}]}
    db_pipeline._write_report_files(tmp_path, "mixed", rows, summary, source_records=records)
    return records, rows, summary


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_group_saved_reports_preserves_evidence_and_recalculates_counts(tmp_path, monkeypatch):
    setup_reports(tmp_path, monkeypatch)
    original_qa = read(tmp_path / "mixed_qa_report.json")
    original_verified = read(tmp_path / "mixed_verified_report.json")
    original_queries = read(tmp_path / "mixed_verification_queries.json")
    originals = {path.name: path.read_bytes() for path in tmp_path.iterdir() if path.is_file()}
    index = asset_report_groups.group_database_report_files(tmp_path, "mixed")
    assert index["total_records"] == 3
    assert index["total_checks"] == 4
    assert {item["asset_type"]: item["total_records"] for item in index["assets"]} == {"Artwork": 2, "Watch": 1}
    all_qa, all_records, all_executions = [], [], []
    for asset, count, status in (("artwork", 2, "PASS"), ("watch", 1, "FAIL")):
        folder = tmp_path / f"{asset}-report"
        stem = folder.name
        qa = read(folder / f"{stem}_qa_report.json")
        summary = read(folder / f"{stem}_summary.json")
        verified = read(folder / f"{stem}_verified_report.json")
        queries = read(folder / f"{stem}_verification_queries.json")
        assert summary["total_records"] == count
        assert summary["overall_status"] == status
        assert summary["total_checks"] == len(qa)
        assert summary["records_found_in_db"] == count
        assert queries["checks"] == qa
        assert summary["duplicate_findings"] == (1 if asset == "watch" else 0)
        assert summary["status_counts_by_table"] == dict(Counter(row["table"] for row in qa))
        references = {row["sql_template_id"] for row in qa}
        references.update(row["query"]["query_id"] for row in queries["record_checks"])
        assert references == {template["query_id"] for template in queries["query_templates"]}
        assert (folder / f"{stem}_verified_report.docx").is_file()
        with (folder / f"{stem}_qa_report.csv").open(newline="", encoding="utf-8") as handle:
            assert len(list(csv.DictReader(handle))) == len(qa)
        all_qa.extend(qa)
        all_records.extend(verified["records"])
        all_executions.extend(queries["record_checks"])
    assert sorted(all_qa, key=lambda row: (row["record_index"], row["check_id"])) == sorted(original_qa, key=lambda row: (row["record_index"], row["check_id"]))
    assert sorted(all_records, key=lambda row: row["record_index"]) == original_verified["records"]
    assert sorted(all_executions, key=lambda row: row["sequence"]) == original_queries["record_checks"]
    for name, content in originals.items():
        assert (tmp_path / "_combined" / name).read_bytes() == content


def test_future_database_reports_group_by_asset(tmp_path, monkeypatch):
    records, rows, _ = setup_reports(tmp_path / "source", monkeypatch)
    before = copy.deepcopy(rows)
    batch = InputBatch(Path("mixed.json"), tuple(records), {"Artwork": 2, "Watch": 1}, source_available=False, source_name="GOOGLE_CLOUD_SQL")
    output = tmp_path / "future"
    db_pipeline._write_verification_reports([batch], rows, loaded_records=0, load_failures=0,
                                            records_found=3, missing_records=0, verification_queries=[],
                                            report_run_dir=output, group_by_asset=True)
    assert read(output / "run_summary.json")["total_records"] == 3
    assert (output / "artwork-report" / "artwork-report_verified_report.json").is_file()
    assert (output / "watch-report" / "watch-report_verified_report.json").is_file()
    assert not list(output.glob("mixed*"))
    assert not (output / "_combined" / "mixed_verified_report.docx").exists()
    assert rows == before


def test_does_not_overwrite_existing_asset_reports(tmp_path, monkeypatch):
    setup_reports(tmp_path, monkeypatch)
    (tmp_path / "artwork-report").mkdir()
    with pytest.raises(FileExistsError):
        asset_report_groups.group_database_report_files(tmp_path, "mixed")
    assert (tmp_path / "mixed_qa_report.json").is_file()
