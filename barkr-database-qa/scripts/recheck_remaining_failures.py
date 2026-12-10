"""Inspect saved skipped, duplicate, and unmapped findings using read-only SQL."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

import psycopg2

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
from src.database import load_config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    records, failures, mapping_fields = {}, defaultdict(list), {}
    for path in sorted(args.run_dir.glob("*-report/*_qa_report.json")):
        for row in json.loads(path.read_text(encoding="utf-8")):
            key = row["record_identifier"].get("asset_listing_id")
            if key is not None:
                records[key] = {"json_id": row["json_id"], "asset_type": row["asset_type"], "asset_listing_id": key}
            if row.get("status") == "FAIL":
                failures[row.get("reason")].append(row)
            if row.get("reason") == "NOT_MAPPED":
                mapping_fields[row["field"]] = {"table": row["table"], "column": row["column"]}
    config = load_config(PROJECT_ROOT)
    conn = psycopg2.connect(host=config.host, port=config.port, dbname=config.dbname, user=config.user,
                            password=config.password, connect_timeout=5,
                            options="-c default_transaction_read_only=on -c statement_timeout=15000",
                            application_name="barkr_remaining_failure_recheck")
    conn.autocommit = True

    def select(sql, params=()):
        with conn.cursor() as cur:
            cur.execute(sql, params)
            columns = [column.name for column in cur.description]
            return [dict(zip(columns, row)) for row in cur.fetchall()]

    try:
        if select("SHOW transaction_read_only")[0]["transaction_read_only"] != "on":
            raise RuntimeError("Connection must be read-only.")
        prices = select(
            'SELECT ap.asset_price_id, ap.asset_listing_id, ap.pricing_type_id, pt.pricing_type, '
            'pt.pricing_type_id AS matched_pricing_type_id, ap.currency_id, ap.effective_date, ap.amount, ap.amount_usd '
            'FROM public."AssetPrice" AS ap LEFT JOIN public."PricingType" AS pt ON pt.pricing_type_id=ap.pricing_type_id '
            'WHERE ap.asset_listing_id=ANY(%s::uuid[]) ORDER BY ap.asset_listing_id, ap.pricing_type_id, ap.currency_id',
            (list(records),))
        schema_rows = select(
            'SELECT table_name, column_name, data_type FROM information_schema.columns '
            'WHERE table_schema=%s AND table_name=ANY(%s) ORDER BY table_name, ordinal_position',
            ("public", ["AssetListing", "AssetProcessing", "GPUFeatures", "AssetPrice", "PricingType"]))
        pricing_types = select('SELECT pricing_type_id, pricing_type FROM public."PricingType" ORDER BY pricing_type_id')
    finally:
        conn.close()

    prices_by_listing = defaultdict(list)
    for price in prices:
        prices_by_listing[str(price["asset_listing_id"])].append(price)
    skipped_records, duplicate_records = [], []
    for record in records.values():
        asset, listing = record["asset_type"], record["asset_listing_id"]
        if asset not in {"Artwork", "Jewelry", "Watch"}:
            continue
        price_rows = prices_by_listing[listing]
        invalid_types = [price for price in price_rows if price["matched_pricing_type_id"] is None
                         or not str(price["pricing_type"] or "").strip()]
        skipped_records.append({**record, "price_rows": len(price_rows),
                                "pricing_type_reference_status": "PASS" if price_rows and not invalid_types else "REVIEW_REQUIRED",
                                "resolved_pricing_types": sorted({str(price["pricing_type"]) for price in price_rows}),
                                "invalid_pricing_type_rows": invalid_types})
        keys = Counter((str(price["asset_listing_id"]), price["pricing_type_id"], price["currency_id"]) for price in price_rows)
        duplicates = [{"asset_listing_id": key[0], "pricing_type_id": key[1], "currency_id": key[2], "count": count}
                      for key, count in keys.items() if count > 1]
        duplicate_records.append({**record, "price_rows": len(price_rows),
                                  "duplicate_business_keys": duplicates,
                                  "business_key_unique": bool(price_rows) and not duplicates,
                                  "prices": price_rows})
    columns_by_table = defaultdict(set)
    for column in schema_rows:
        columns_by_table[column["table_name"]].add(column["column_name"])
    mapping_results = [{"field": field, **mapping,
                        "mapped_column_exists": mapping["column"] in columns_by_table[mapping["table"]],
                        "data_jsonb_fallback_exists": any(column["table_name"] == mapping["table"] and column["column_name"] == "data"
                                                          and column["data_type"] in {"json", "jsonb"} for column in schema_rows)}
                       for field, mapping in mapping_fields.items()]
    gpu_records = [{**record, "asset_price_rows": len(prices_by_listing[record["asset_listing_id"]]),
                    "stored_price_types": sorted({str(price["pricing_type"]) for price in prices_by_listing[record["asset_listing_id"]]})}
                   for record in records.values() if record["asset_type"] == "GPU"]
    audit = {"report_type": "LIVE_REMAINING_FAILURE_RECHECK", "checked_at_utc": datetime.now(timezone.utc).isoformat(),
             "read_only": True, "original_reports_modified": False, "verifier_code_modified": False,
             "summary": {
                 "skipped_checks_in_saved_report": len(failures["SKIPPED_DEPENDENCY_FAILURE"]),
                 "pricing_type_checks_passed": sum(row["pricing_type_reference_status"] == "PASS" for row in skipped_records),
                 "duplicate_checks_in_saved_report": len(failures["DUPLICATE"]),
                 "price_listings_checked_for_duplicates": len(duplicate_records),
                 "price_listings_with_unique_business_keys": sum(row["business_key_unique"] for row in duplicate_records),
                 "actual_duplicate_business_key_groups": sum(len(row["duplicate_business_keys"]) for row in duplicate_records),
                 "not_mapped_checks_in_saved_report": len(failures["NOT_MAPPED"]),
                 "distinct_gpu_fields_checked": len(mapping_results),
                 "mapped_columns_absent": sum(not row["mapped_column_exists"] for row in mapping_results),
                 "gpu_listings_with_price_rows": sum(row["asset_price_rows"] > 0 for row in gpu_records),
                 "gpu_listings_without_price_rows": sum(row["asset_price_rows"] == 0 for row in gpu_records)},
             "pricing_type_reference_checks": skipped_records, "price_business_key_checks": duplicate_records,
             "gpu_mapping_checks": mapping_results, "gpu_price_availability": gpu_records,
             "live_schema_columns": schema_rows, "live_pricing_type_catalog": pricing_types}
    output = args.run_dir / "live_remaining_failure_recheck.json"
    output.write_text(json.dumps(audit, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    print(json.dumps({"summary": audit["summary"], "gpu_mapping_checks": mapping_results,
                      "pricing_types": pricing_types, "audit": str(output)}, default=str))


if __name__ == "__main__":
    main()
