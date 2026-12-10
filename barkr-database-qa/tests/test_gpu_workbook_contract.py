from copy import deepcopy
from decimal import Decimal
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from src import db_pipeline, db_verifier
from src.gpu_contract import QA_EXCLUDED_COLUMNS, classify_schema_rows, evaluate_gpu_contract, parse_count
from src.input_validator import InputBatch
from scripts import sync_gpu_process


@pytest.mark.parametrize("value,expected", [(None, None), (10, 10), (" 10 ", 10), (1064.0, 1064), (Decimal("1064.0"), 1064)])
def test_workbook_count_inputs(value, expected):
    assert parse_count(value) == expected


@pytest.mark.parametrize("value", [True, "10.0", "10.5", 0.5, float("nan"), float("inf"), "N/A"])
def test_invalid_count_inputs(value):
    with pytest.raises(ValueError):
        parse_count(value)


def test_workbook_sample_inconsistencies_are_reported_without_rewriting_values():
    values = {"system_type": "rack", "rack_count": "10", "server_per_rack": 100, "server_count": "500",
              "gpu_per_rack": 72, "gpu_per_server": 8, "gpu_count": 1064.0}
    before = deepcopy(values)
    failures = [row for row in evaluate_gpu_contract(values) if row["status"] != "PASS"]
    assert {row["check_id"]: row["expected"] for row in failures} == {
        "GPU-WORKBOOK-SERVER-COUNT": 1000, "GPU-WORKBOOK-GPU-COUNT-BY-RACK": 720,
        "GPU-WORKBOOK-GPU-COUNT-BY-SERVER": 8000}
    assert values == before


def test_consistent_rack_totals_pass():
    values = {"system_type": "rack", "rack_count": 2, "server_per_rack": 3, "server_count": 6,
              "gpu_per_rack": 12, "gpu_per_server": 4, "gpu_count": 24}
    assert all(row["status"] == "PASS" for row in evaluate_gpu_contract(values))


def test_missing_formula_inputs_are_not_replaced_with_zero():
    rows = evaluate_gpu_contract({"system_type": "rack", "rack_count": None, "gpu_count": 12})
    assert not any("formula_inputs" in row for row in rows)
    assert all(row["status"] == "PASS" for row in rows)


@pytest.mark.parametrize("value,status", [("N/A", "FAIL"), ("gpu", "FAIL"), (None, "NOT_VERIFIABLE"), ("server", "PASS")])
def test_system_type_policy(value, status):
    row = next(row for row in evaluate_gpu_contract({"system_type": value}) if row["field"] == "system_type")
    assert row["status"] == status


def test_gpu_rules_use_cached_database_readback_and_keep_workbook_provenance(monkeypatch):
    listing_id = "listing"
    context = {"auction_lot": {"asset_listing_id": listing_id}, "feature": {"gpu_id": 1},
               "_direct_row_cache": {("GPUFeatures", "asset_listing_id", listing_id): ([{"gpu_count": 1.5}], None)}}
    query = Mock()
    monkeypatch.setattr(db_verifier, "_run_select", query)
    fields = [{"field": "system_type", "status": "PASS", "actual_value": "server"}]
    rows = db_verifier._verify_gpu_workbook_checks(None, "run", "file", 1, {"ID": "id", "asset_type": "GPU"}, fields, context, {"GPUFeatures": "GPUFeatures"})
    failure = next(row for row in rows if row["status"] == "TYPE_ERROR")
    public = db_pipeline._format_qa_result(failure)
    assert public["workbook_rule"] == {"workbook": "GPU.xlsx", "sheet": "GPUV2", "row": 62}
    assert public["evaluation_mode"] == "DERIVED_FROM_DATABASE_READBACK"
    assert public["mapping_status"] == "PASS"
    query.assert_not_called()


def test_source_count_string_is_validated_before_database_query(monkeypatch):
    select = Mock()
    monkeypatch.setattr(db_verifier, "_run_select", select)
    row = db_verifier._verify_focused_field(None, "run", "file", 1, {"ID": "one", "asset_type": "GPU", "rack_count": "10.0"}, "gpu",
                                           {"json_key": "rack_count", "db_table": "GPUFeatures", "db_column": "rack_count", "db_data_type": "integer"},
                                           {}, {}, {}, True)
    assert row["status"] == "TYPE_ERROR"
    select.assert_not_called()


def test_marketplace_source_normalization_preserves_original_input():
    record = {"asset_type": "GPU", "data_source": "marketplace"}
    assert db_verifier._coerce_expected_for_record(record, {"json_key": "data_source", "db_table": "DataSource"}) == "Marketplace"
    assert record["data_source"] == "marketplace"


@pytest.mark.parametrize("source_available", [False, True])
def test_database_mode_queries_mapped_storage_without_workbook_business_checks(monkeypatch, source_available):
    item = {"json_key": "gpu_count", "db_table": "GPUFeatures", "db_column": "gpu_count", "db_data_type": "double precision"}
    monkeypatch.setattr(db_verifier, "_load_asset_mappings", lambda *_: [item])
    monkeypatch.setattr(db_verifier, "_database_price_mappings", lambda mappings: mappings)
    monkeypatch.setattr(db_verifier, "_resolve_record_context", lambda *_: (
        {"auction_lot": {"asset_listing_id": "listing"}, "feature": {"gpu_id": 1}}, []))
    monkeypatch.setattr(db_verifier, "_verify_asset_price_values", lambda *_: [])
    monkeypatch.setattr(db_verifier, "_verify_lookup_duplicates", lambda *_: [])
    select = Mock(return_value=([{"gpu_count": 1064.0}], None))
    monkeypatch.setattr(db_verifier, "_run_select", select)
    business_checks = Mock(return_value=[])
    monkeypatch.setattr(db_verifier, "_verify_gpu_workbook_checks", business_checks)
    record = {"ID": "one", "asset_type": "GPU", "gpu_count": 1064.0}
    batch = InputBatch(Path("gpu.json"), (record,), {"GPU": 1}, source_available=source_available)
    result = db_verifier._verify_batches_focused(None, [batch], {"GPUFeatures": "GPUFeatures"}, {"GPUFeatures": {"gpu_count", "asset_listing_id"}})
    assert len(result.rows) == 1
    assert result.rows[0]["status"] == "PASS"
    assert result.rows[0]["actual_value"] == 1064.0
    assert result.rows[0]["table"] == "GPUFeatures"
    assert 'FROM "GPUFeatures"' in select.call_args.args[1]
    assert select.call_args.args[2] == ("listing",)
    assert business_checks.call_count == int(source_available)


@pytest.mark.parametrize("label,matched_id,status", [("N/A", 2, "PASS"), ("gpu", 2, "PASS"), ("N/A", None, "ORPHAN_FOREIGN_KEY")])
def test_system_type_storage_qa_follows_actual_fk_without_rejecting_stored_labels(monkeypatch, label, matched_id, status):
    select = Mock(return_value=([{"foreign_key_value": 2, "referenced_record_id": matched_id,
                                 "referenced_row": {"system_type": label} if matched_id else {}}], None))
    monkeypatch.setattr(db_verifier, "_run_select", select)
    mapping = {"json_key": "system_type", "db_table": "GPUSystem", "db_column": "system_type", "rules": ["required"]}
    row = db_verifier._verify_focused_field(None, "run", "gpu.json", 1, {"ID": "one", "asset_type": "GPU"}, "gpu", mapping,
                                           {"auction_lot": {"asset_listing_id": "listing"}, "feature": {"gpu_id": 1}},
                                           {"GPUFeatures": "GPUFeatures", "GPUSystem": "GPUSystem"}, {}, False)
    assert row["status"] == status
    assert row["foreign_key_value"] == 2
    if matched_id:
        assert row["actual_value"] == label
    sql, params = select.call_args.args[1:]
    assert 'FROM "GPUFeatures" AS src' in sql
    assert 'LEFT JOIN "GPUSystem" AS ref ON src."system_type_id" = ref."system_type_id"' in sql
    assert 'WHERE src."asset_listing_id" = %s' in sql
    assert params == ("listing",)


def test_sync_uses_live_schema_and_excludes_undefined_selected_price_pointer(tmp_path, monkeypatch):
    project = tmp_path / "project"
    config = project / "config/sot_feature_rules"
    config.mkdir(parents=True)
    (config / "gpu.json").write_text(json.dumps({"features": {"auction_house": {}, "gpu_count": {"rules": ["float"]}}}))
    workbook = tmp_path / "GPU.xlsx"
    workbook.write_bytes(b"fixture; read_rows is mocked")
    rows = [(3, {"A": "Source", "B": "source_name", "C": "source_name", "D": "Validate source allow-list; complete values are not supplied."}),
            (19, {"A": "AssetListing", "B": "asset_price_id", "C": "asset_price", "D": "Conditional selected-price pointer."}),
            (62, {"A": "GPUFeatures", "B": "gpu_count", "C": "gpu_count", "D": "Integer or NULL; preserve input and check formulas."})]
    monkeypatch.setattr(sync_gpu_process, "read_rows", lambda *_: rows)
    schema = tmp_path / "schema.json"
    schema.write_text(json.dumps({"live_schema": [{"table_name": "Source", "column_name": "source_name", "data_type": "character varying", "is_nullable": "NO"},
                                                    {"table_name": "GPUFeatures", "column_name": "gpu_count", "data_type": "double precision", "is_nullable": "YES"}]}))
    sync_gpu_process.sync(workbook, project, schema)
    updated = json.loads((config / "gpu.json").read_text())
    assert updated["process_workbook"] == "GPU.xlsx"
    pointer = next(row for row in updated["mappings"] if row["db_column"] == "asset_price_id")
    assert pointer["qa_excluded"] and pointer["json_key"] is None
    assert updated["features"]["gpu_count"]["data_type"] == "integer"
    assert "float" not in updated["features"]["gpu_count"]["rules"]
    assert updated["features"]["source_name"]["db_table"] == "Source"
    assert "Not supplied" in updated["loading_policy"]["source_name_allowlist"]


@pytest.mark.parametrize("excluded_columns_exist", [False, True])
def test_all_five_user_exclusions_preserve_normalized_price_checks(tmp_path, monkeypatch, excluded_columns_exist):
    project = tmp_path / "project"
    config = project / "config/sot_feature_rules"
    config.mkdir(parents=True)
    (config / "gpu.json").write_text(json.dumps({"features": {}}))
    workbook = tmp_path / "GPU (1).xlsx"
    workbook.write_bytes(b"fixture; workbook reader is mocked")
    excluded_rows = [(i, {"A": table, "B": column, "C": "asset_price" if table == "AssetListing" else column,
                         "D": "Excluded by the user."}) for i, (table, column) in enumerate(sorted(QA_EXCLUDED_COLUMNS), 1)]
    rows = [*excluded_rows, (32, {"A": "AssetPrice", "B": "amount", "C": "asset_price[].amount", "D": "Numeric value."})]
    reader = Mock(return_value=rows)
    monkeypatch.setattr(sync_gpu_process, "read_rows", reader)
    schema_rows = [{"table_name": "AssetPrice", "column_name": "amount", "data_type": "double precision", "is_nullable": "YES"}]
    if excluded_columns_exist:
        schema_rows.extend({"table_name": table, "column_name": column, "data_type": "numeric", "is_nullable": "YES"}
                           for table, column in QA_EXCLUDED_COLUMNS)
    schema = tmp_path / "schema.json"
    schema.write_text(json.dumps({"live_schema": schema_rows}))
    sync_gpu_process.sync(workbook, project, schema, "GPU")
    reader.assert_called_once_with(workbook, "GPU")
    updated = json.loads((config / "gpu.json").read_text())
    excluded = [item for item in updated["mappings"] if item.get("qa_excluded")]
    assert len(excluded) == 5
    assert all(item["json_key"] is None for item in excluded)
    assert updated["process_sheet"] == "GPU"
    assert updated["feature_count"] == 1
    monkeypatch.setattr(db_verifier, "GUIDE_DIR", config)
    active = db_verifier._database_price_mappings(db_verifier._load_asset_mappings("gpu"))
    assert not any((item["db_table"], item["db_column"]) in QA_EXCLUDED_COLUMNS for item in active)
    assert len([item for item in active if str(item.get("json_key")).startswith("asset_price[].")]) == 5
    classified = classify_schema_rows([{"table": cells["A"], "column": cells["B"]} for _, cells in rows], schema_rows)
    assert classified["schema_status"] == "PASS"
    assert len(classified["ignored_workbook_columns"]) == 5
    assert classified["blocking_missing_workbook_columns"] == []


def test_exclusions_do_not_hide_unrelated_missing_columns():
    rows = [{"table": "GPUFeatures", "column": "gpu_count"}, {"table": "AssetListing", "column": "asset_price_id"}]
    review = classify_schema_rows(rows, [])
    assert review["schema_status"] == "FAIL"
    assert review["blocking_missing_workbook_columns"] == [rows[0]]
