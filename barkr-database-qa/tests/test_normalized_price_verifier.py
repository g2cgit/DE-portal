from copy import deepcopy
import csv
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src import db_pipeline, db_verifier as verifier, verified_report
from src.input_validator import InputBatch


TABLES = {name: name for name in ("AssetPrice", "PricingType", "Currency")}
RECORD = {"ID": "one", "asset_type": "GPU"}


def price(price_id="p1", type_id=1, kind="low_estimate", currency_id=2, code="USD", amount=10):
    return {"asset_price_id": price_id, "asset_listing_id": "listing", "pricing_type_id": type_id,
            "pricing_type": kind, "matched_pricing_type_id": type_id, "currency_id": currency_id,
            "currency_code": code, "matched_currency_id": currency_id, "effective_date": None,
            "amount": amount, "amount_usd": amount}


def mapping(field="asset_price[].amount"):
    return next(row for row in verifier._database_price_mappings([]) if row["json_key"] == field)


def check(monkeypatch, prices, field="asset_price[].amount", *, source=False, record=None, context=None, selected_mapping=None, error=None):
    select = Mock(return_value=(prices, error))
    monkeypatch.setattr(verifier, "_run_select", select)
    context = context if context is not None else {"auction_lot": {"asset_listing_id": "listing"}}
    result = verifier._verify_focused_field(None, "run", "input.json", 1, record or RECORD, "gpu",
                                             selected_mapping or mapping(field), context, TABLES, {}, source)
    return result, select


def test_cloud_gpu_mappings_use_real_price_tables_without_guessing_legacy_values():
    original = [{"json_key": field, "db_table": "GPUFeatures", "db_column": field} for field in verifier.LEGACY_PRICE_FIELDS]
    original += [{"json_key": "currency", "db_table": "Currency", "db_column": "currency_code"},
                 {"json_key": "gpu_count", "db_table": "GPUFeatures", "db_column": "gpu_count"}]
    before = deepcopy(original)
    normalized = verifier._database_price_mappings(original)
    assert len(normalized) == 6
    assert not any(item["json_key"] in verifier.LEGACY_PRICE_FIELDS for item in normalized)
    assert {item["json_key"] for item in normalized if item["db_table"] == "AssetPrice"} == {
        "asset_price[].effective_date", "asset_price[].amount", "asset_price[].amount_usd"}
    assert original == before


def test_multiple_prices_are_read_once_and_each_value_is_retained(monkeypatch):
    prices = [price(), price("p2", 2, "high_estimate", amount=20)]
    select = Mock(return_value=(prices, None))
    monkeypatch.setattr(verifier, "_run_select", select)
    context = {"auction_lot": {"asset_listing_id": "listing"}}
    rows = [verifier._verify_focused_field(None, "run", "input", 1, RECORD, "gpu", item, context, TABLES, {}, False)
            for item in verifier._database_price_mappings([])]
    assert all(row["status"] == "PASS" for row in rows)
    assert all(row["mapping_status"] == "PASS" for row in rows)
    assert select.call_count == 1
    assert [row["query_executed"] for row in rows] == [True, False, False, False, False]
    currency = next(row for row in rows if row["table"] == "Currency")
    assert currency["foreign_key_value"] == currency["referenced_record_identifier"] == 2
    assert currency["actual_value"] == "USD"
    amount = next(row for row in rows if row["column"] == "amount")
    assert [item["value"] for item in amount["actual_value"]] == [10, 20]
    assert 'LEFT JOIN "PricingType"' in select.call_args.args[1]
    assert 'LEFT JOIN "Currency"' in select.call_args.args[1]
    assert "DISTINCT" not in select.call_args.args[1]


def test_multiple_currencies_are_valid_and_report_each_reference(monkeypatch):
    row, _ = check(monkeypatch, [price(), price("p2", currency_id=3, code="EUR")], "asset_price[].currency")
    assert row["status"] == "PASS"
    assert row["foreign_key_value"] == [2, 3]
    assert row["actual_value"] == ["USD", "EUR"]


@pytest.mark.parametrize("asset_type,code,source,status", [
    ("GPU", "N/A", False, "PASS"), ("GPU", "N/A", True, "FAIL"),
    ("GPU", "USD", True, "PASS"), ("GPU", "USD", False, "PASS"), ("Watch", "HK$", True, "PASS")])
def test_gpu_currency_business_rule_is_source_only_while_database_qa_follows_stored_id(monkeypatch, asset_type, code, source, status):
    record = {**RECORD, "asset_type": asset_type,
              "asset_price": [{"pricing_type": "low_estimate", "currency": code, "amount": 10}]}
    row, _ = check(monkeypatch, [price(code=code)], "asset_price[].currency", record=record, source=source)
    assert row["status"] == status
    assert row["foreign_key_value"] == 2


def test_real_repeated_business_key_is_still_a_duplicate(monkeypatch):
    row, _ = check(monkeypatch, [price(), price("p2")])
    assert row["status"] == "DUPLICATE"
    assert len(row["price_row_results"]) == 2


@pytest.mark.parametrize("field,matched", [("asset_price[].currency", "matched_currency_id"), ("asset_price[].pricing_type", "matched_pricing_type_id")])
def test_orphan_price_reference_is_not_hidden(monkeypatch, field, matched):
    value = price()
    value[matched] = None
    row, _ = check(monkeypatch, [value], field)
    assert row["status"] == "ORPHAN_FOREIGN_KEY"


def test_absent_prices_remain_unverified_in_database_mode(monkeypatch):
    row, _ = check(monkeypatch, [], "asset_price[].currency")
    assert row["status"] == "NOT_VERIFIABLE"
    assert row["actual_value"] is None
    assert "No AssetPrice rows" in row["message"]
    assert row["status"] in verifier.FAILURE_STATUSES


@pytest.mark.parametrize("prices,error,context,outcome,count,evaluation", [
    ([], None, {"auction_lot": {"asset_listing_id": "listing"}}, "NO_PRICE_ROWS", 0, "NOT_ATTEMPTED_NO_PRICE_ROWS"),
    ([], "connection lost", {"auction_lot": {"asset_listing_id": "listing"}}, "QUERY_ERROR", None, "NOT_ATTEMPTED_QUERY_ERROR"),
    ([], None, {}, "PARENT_LISTING_UNRESOLVED", None, "NOT_ATTEMPTED_PARENT_LISTING_UNRESOLVED"),
    ([price(currency_id=None, code=None)], None, {"auction_lot": {"asset_listing_id": "listing"}}, "ROWS_FOUND", 1, "EVALUATED"),
    ([price()], None, {"auction_lot": {"asset_listing_id": "listing"}}, "ROWS_FOUND", 1, "EVALUATED"),
])
def test_price_evidence_distinguishes_absent_child_rows_errors_and_stored_nulls(monkeypatch, prices, error, context, outcome, count, evaluation):
    row, _ = check(monkeypatch, prices, "asset_price[].currency", context=context, error=error)
    public = db_pipeline._format_qa_result(row)
    team = verified_report._format_check(row, RECORD, "input.json", 1)
    assert public["price_lookup"]["result"] == outcome
    assert public["price_lookup"]["row_count"] == count
    assert public["foreign_key_evaluation"] == evaluation
    assert team["price_lookup"] == public["price_lookup"]
    assert team["database_key"]["evaluation"] == evaluation
    path = public["foreign_key_check"]
    assert path["step_0_listing_to_price"]["child_table"] == "AssetPrice"
    for name in ("step_1_start", "step_2_follow_id", "step_3_resolved_row"):
        assert path[name]["evaluation"] == evaluation
        assert ("blocked_by" in path[name]) == (evaluation != "EVALUATED")
    if outcome == "NO_PRICE_ROWS":
        assert public["status_basis"] == "PRICE_ROW_AVAILABILITY"
        assert public["reason"] == "NOT_VERIFIABLE"
    if prices and prices[0]["currency_id"] is None:
        assert public["reason"] == "ORPHAN_FOREIGN_KEY"


def test_cached_empty_price_read_is_not_reported_as_an_unexecuted_or_failed_lookup(monkeypatch):
    context = {"auction_lot": {"asset_listing_id": "listing"}}
    first, select = check(monkeypatch, [], "asset_price[].pricing_type", context=context)
    second = verifier._verify_focused_field(None, "run", "input.json", 1, RECORD, "gpu",
                                            mapping("asset_price[].currency"), context, TABLES, {}, False)
    assert first["price_lookup"]["query_result_source"] == "DATABASE_QUERY"
    assert second["query_executed"] is False
    assert second["price_lookup"]["query_result_source"] == "CACHED_QUERY_RESULT"
    assert second["price_lookup"]["row_count"] == 0
    assert second["foreign_key_evaluation"] == "NOT_ATTEMPTED_NO_PRICE_ROWS"
    select.assert_called_once()


def test_missing_price_evidence_survives_written_report_bundle(tmp_path, monkeypatch):
    monkeypatch.setattr(verifier, "_run_select", Mock(return_value=([], None)))
    monkeypatch.setattr(db_pipeline, "write_notification_summary", lambda *_: tmp_path / "notification.json")
    context = {"auction_lot": {"asset_listing_id": "listing"}}
    rows = [verifier._verify_focused_field(None, "run", "input.json", 1, RECORD, "gpu", item, context, TABLES, {}, False)
            for item in verifier._database_price_mappings([])]
    summary = {"input_file": "input.json", "total_records": 1, "total_checks": 5, "overall_status": "FAIL",
               "status_counts": {"NOT_VERIFIABLE": 5}, "verification_queries": [{
                   "query_id": rows[0]["sql_template_id"], "sql": rows[0]["sql"], "executions": [{
                       "json_id": RECORD["ID"], "check_id": rows[0]["check_id"], "parameters": rows[0]["query_parameters"]}]}]}
    db_pipeline._write_report_files(tmp_path, "gpu", rows, summary, source_records=[RECORD], write_docx=False)
    qa = json.loads((tmp_path / "gpu_qa_report.json").read_text())
    query = json.loads((tmp_path / "gpu_verification_queries.json").read_text())
    team = json.loads((tmp_path / "gpu_verified_report.json").read_text())
    with (tmp_path / "gpu_qa_report.csv").open(newline="", encoding="utf-8") as handle:
        csv_rows = list(csv.DictReader(handle))
    team_checks = [field for record in team["records"] for table in record["tables"] for field in table["fields"]]
    for checks in (qa, query["checks"], team_checks):
        assert len(checks) == 5
        assert all(row["price_lookup"]["result"] == "NO_PRICE_ROWS" for row in checks)
        assert all(row["status"] == "FAIL" and row["reason"] == "NOT_VERIFIABLE" for row in checks)
    assert all(json.loads(row["price_lookup"])["row_count"] == 0 for row in csv_rows)
    assert [json.loads(row["price_lookup"])["query_result_source"] for row in csv_rows] == ["DATABASE_QUERY"] + ["CACHED_QUERY_RESULT"] * 4
    for row in csv_rows:
        if row["table"] in {"Currency", "PricingType"}:
            assert row["foreign_key_evaluation"] == "NOT_ATTEMPTED_NO_PRICE_ROWS"
    assert query["record_checks"][0]["price_lookup"]["row_count"] == 0


def test_nullable_usd_value_is_permitted_in_database_mode(monkeypatch):
    value = price()
    value["amount_usd"] = None
    row, _ = check(monkeypatch, [value], "asset_price[].amount_usd")
    assert row["status"] == "PASS"
    assert row["actual_value"][0]["value"] is None
    assert row["value_status"] == "NOT_VERIFIABLE"


def test_required_price_value_still_fails(monkeypatch):
    value = price()
    value["amount"] = None
    required = mapping()
    required["rules"] = ["required"]
    row, _ = check(monkeypatch, [value], selected_mapping=required)
    assert row["status"] == "FAIL"


@pytest.mark.parametrize("value", [float("nan"), float("inf"), "not a price"])
def test_invalid_numeric_prices_are_not_passed(monkeypatch, value):
    row, _ = check(monkeypatch, [price(amount=value)])
    assert row["status"] == "TYPE_ERROR"


def test_source_comparison_matches_by_type_currency_rather_than_array_order(monkeypatch):
    record = {**RECORD, "asset_price": [{"pricing_type": "high_estimate", "currency": "USD", "amount": 20},
                                        {"pricing_type": "low_estimate", "currency": "USD", "amount": 10}]}
    row, _ = check(monkeypatch, [price(), price("p2", 2, "high_estimate", amount=20)], source=True, record=record)
    assert row["status"] == "PASS"
    record["asset_price"][0]["amount"] = 30
    row, _ = check(monkeypatch, [price(), price("p2", 2, "high_estimate", amount=20)], source=True, record=record)
    assert row["status"] == "FAIL"


def test_missing_source_price_row_does_not_pass(monkeypatch):
    record = {**RECORD, "asset_price": [{"pricing_type": "low_estimate", "currency": "USD", "amount": 10},
                                        {"pricing_type": "high_estimate", "currency": "USD", "amount": 20}]}
    row, _ = check(monkeypatch, [price()], source=True, record=record)
    assert row["status"] == "FAIL"


def test_empty_source_array_and_empty_database_are_consistent(monkeypatch):
    row, _ = check(monkeypatch, [], source=True, record={**RECORD, "asset_price": []})
    assert row["status"] == "PASS"
    public = db_pipeline._format_qa_result(row)
    assert public["message"] == row["message"]
    assert public["price_lookup"]["row_count"] == 0


def test_empty_source_currency_array_does_not_claim_a_foreign_key_was_followed(monkeypatch):
    row, _ = check(monkeypatch, [], "asset_price[].currency", source=True, record={**RECORD, "asset_price": []})
    public = db_pipeline._format_qa_result(row)
    assert public["status"] == "PASS"
    assert public["message"] == "Source has an empty price array and no database price rows exist."
    assert public["foreign_key_evaluation"] == "NOT_ATTEMPTED_NO_PRICE_ROWS"


def test_query_failure_keeps_error_instead_of_passing_or_misreporting_null(monkeypatch):
    row, _ = check(monkeypatch, [], error="query unavailable")
    assert row["status"] == "QUERY_ERROR"
    assert row["mapping_status"] == "NOT_VERIFIABLE"


def test_nested_price_mappings_are_included_for_source_json(monkeypatch):
    monkeypatch.setattr(verifier, "_load_asset_mappings", lambda *_: [mapping()])
    monkeypatch.setattr(verifier, "_resolve_record_context", lambda *_: ({"auction_lot": {"asset_listing_id": "listing"}}, []))
    monkeypatch.setattr(verifier, "_verify_asset_price_values", lambda *_: [])
    monkeypatch.setattr(verifier, "_verify_lookup_duplicates", lambda *_: [])
    monkeypatch.setattr(verifier, "_run_select", lambda *_: ([price()], None))
    record = {**RECORD, "asset_price": [{"pricing_type": "low_estimate", "currency": "USD", "amount": 10}]}
    batch = InputBatch(Path("input.json"), (record,), {"GPU": 1})
    result = verifier._verify_batches_focused(None, [batch], TABLES, {})
    assert len(result.rows) == 1
    assert result.rows[0]["status"] == "PASS"
    public = db_pipeline._format_qa_result(result.rows[0])
    assert public["price_row_results"][0]["actual_value"] == 10
    assert public["verification_scope"] == "SOURCE_PRICE_COMPARISON"


def test_currency_source_normalization_and_currency_code_alias(monkeypatch):
    record = {**RECORD, "asset_price": [{"pricing_type": "low_estimate", "currency_code": " usd ", "amount": 10}]}
    row, _ = check(monkeypatch, [price()], "asset_price[].currency", source=True, record=record)
    assert row["status"] == "PASS"


def test_missing_parent_does_not_execute_price_sql(monkeypatch):
    row, select = check(monkeypatch, [], context={})
    assert row["status"] == "SKIPPED_DEPENDENCY_FAILURE"
    select.assert_not_called()


def test_missing_normalized_schema_column_is_reported_before_query(monkeypatch):
    select = Mock()
    monkeypatch.setattr(verifier, "_run_select", select)
    row = verifier._verify_focused_field(None, "run", "source", 1, RECORD, "gpu", mapping(),
                                         {"auction_lot": {"asset_listing_id": "listing"}}, TABLES,
                                         {"AssetPrice": {"asset_listing_id"}}, False)
    assert row["status"] == "NOT_MAPPED"
    assert "AssetPrice.amount" in row["message"]
    select.assert_not_called()


def test_generalized_json_fallback_uses_listing_id(monkeypatch):
    select = Mock(return_value=([{"actual_value": "ten"}], None))
    monkeypatch.setattr(verifier, "_run_select", select)
    item = {"json_key": "extra", "db_table": "GPUFeatures", "db_column": "extra"}
    row = verifier._verify_focused_field(None, "run", "source", 1, RECORD, "gpu", item,
                                         {"auction_lot": {"asset_listing_id": "listing"}, "feature": {"gpu_id": "g"}},
                                         {"GPUFeatures": "GPUFeatures"}, {"GPUFeatures": {"data", "asset_listing_id"}}, False)
    assert row["status"] == "PASS"
    assert 'WHERE "asset_listing_id" = %s' in select.call_args.args[1]
    assert row["query_parameters"] == {"json_key": "extra", "asset_listing_id": "listing"}
