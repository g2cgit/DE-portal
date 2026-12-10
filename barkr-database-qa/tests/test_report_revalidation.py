from copy import deepcopy

from src.report_revalidation import revise_check, revise_verified_check


def row(reason, field="asset_price[].currency", column="currency_code"):
    return {"json_id": "one", "status": "FAIL", "reason": reason, "field": field, "column": column,
            "table": "Currency", "check_id": "CHECK", "check_category": "FOREIGN_KEY_RESOLUTION",
            "severity": "ERROR", "query_executed": reason == "QUERY_ERROR", "mapping_assessment": "NOT_VERIFIABLE",
            "foreign_key_check": {"step_1_start": {"table": "AssetPrice", "id_name": "currency_id", "id_value": None},
                                  "step_2_follow_id": {"from_id_value": None, "to_id_value": None},
                                  "step_3_resolved_row": {"table": "Currency", "id_name": "currency_id", "value_name": "currency_code", "id_value": None, "value": None}},
            "actual_value": None, "corresponding_id_number": None}


def price_evidence(null_usd=False):
    return {"business_key_unique": True, "prices": [
        {"asset_price_id": "p1", "pricing_type_id": 3, "matched_pricing_type_id": 3, "pricing_type": "premium_price", "currency_id": 2,
         "effective_date": "2020-01-01", "amount": "10", "amount_usd": None if null_usd else "10"},
        {"asset_price_id": "p2", "pricing_type_id": 4, "matched_pricing_type_id": 4, "pricing_type": "hammer_price", "currency_id": 2,
         "effective_date": "2020-01-01", "amount": "8", "amount_usd": "8"}]}


def test_retrieved_currency_ids_replace_error_nulls_without_mutating_original():
    original = row("QUERY_ERROR")
    before = deepcopy(original)
    currency = {"corrected_query_succeeded": True, "status": "PASS", "currency_results": [
        {"foreign_key_value": 2, "referenced_record_id": 2, "referenced_row": {"currency_code": "USD"}}]}
    updated = revise_check(original, currency, None, "now", [])
    assert updated["status"] == "PASS"
    assert "reason" not in updated
    assert updated["foreign_key_check"]["step_1_start"]["id_value"] == 2
    assert updated["foreign_key_check"]["step_3_resolved_row"]["value"] == "USD"
    assert original == before
    verified = revise_verified_check({"reason": "QUERY_ERROR", "database_value": None}, updated)
    assert verified["database_value"]["value"] == "USD"
    assert verified["database_key"]["value"] == 2


def test_no_price_rows_remains_a_failure_with_specific_explanation():
    updated = revise_check(row("QUERY_ERROR"), {"corrected_query_succeeded": True, "status": "REVIEW_REQUIRED", "issues": ["NO_PRICE_ROWS"], "currency_results": []}, None, "now", [])
    assert updated["status"] == "FAIL"
    assert updated["reason"] == "MISSING_RECORD"
    assert "no AssetPrice rows" in updated["message"]
    assert updated["actual_value"] is None


def test_pricing_types_can_resolve_for_multiple_price_rows():
    updated = revise_check(row("SKIPPED_DEPENDENCY_FAILURE", "asset_price[].pricing_type", "pricing_type"), None, price_evidence(), "now", ["listing"])
    assert updated["status"] == "PASS"
    assert [value["pricing_type"] for value in updated["actual_value"]] == ["premium_price", "hammer_price"]
    assert updated["query_execution_mode"] == "SHARED_BATCH_READBACK"


def test_multi_price_values_are_retained_instead_of_reporting_duplicate():
    updated = revise_check(row("DUPLICATE", "asset_price[].amount", "amount"), None, price_evidence(), "now", ["listing"])
    assert updated["status"] == "PASS"
    assert [value["value"] for value in updated["actual_value"]] == ["10", "8"]


def test_null_usd_value_is_kept_for_review():
    updated = revise_check(row("DUPLICATE", "asset_price[].amount_usd", "amount_usd"), None, price_evidence(null_usd=True), "now", ["listing"])
    assert updated["status"] == "FAIL"
    assert updated["reason"] == "NOT_VERIFIABLE"
    assert updated["actual_value"][0]["value"] is None


def test_unmapped_value_never_becomes_a_pass():
    original = row("NOT_MAPPED", "rack_price", "rack_price")
    original["table"] = "GPUFeatures"
    updated = revise_check(original, None, None, "now", [])
    assert updated["status"] == "FAIL"
    assert updated["reason"] == "NOT_MAPPED"
    assert not updated["query_executed"]
    assert updated["revalidation"]["classification"] == "UNRESOLVED_MAPPING"


def test_existing_successful_check_is_unchanged():
    original = {"status": "PASS", "actual_value": {"status": "sold"}}
    assert revise_check(original, None, None, "now", []) == original
