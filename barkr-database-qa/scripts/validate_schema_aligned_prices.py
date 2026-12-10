"""Read-only live validation of the pipeline's normalized price checks on a saved sample."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import uuid

import psycopg2

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
from src import db_verifier
from src.database import load_config
from src.db_pipeline import _format_qa_result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    records = {}
    for path in sorted(args.run_dir.glob("*-report/*_qa_report.json")):
        for row in json.loads(path.read_text(encoding="utf-8")):
            listing_id = row.get("record_identifier", {}).get("asset_listing_id")
            if listing_id:
                records[row["json_id"]] = (row["asset_type"], listing_id)
    config = load_config(PROJECT_ROOT)
    conn = psycopg2.connect(host=config.host, port=config.port, dbname=config.dbname, user=config.user,
                            password=config.password, connect_timeout=5,
                            options="-c default_transaction_read_only=on -c statement_timeout=15000",
                            application_name="barkr_schema_aligned_price_validation")
    conn.autocommit = True
    cache, checks, mappings_by_asset = {}, [], {}
    run_id = str(uuid.uuid4())
    try:
        with conn.cursor() as cur:
            cur.execute("SHOW transaction_read_only")
            if cur.fetchone()[0] != "on":
                raise RuntimeError("Live validation requires a read-only connection.")
        tables = db_verifier._resolve_table_names(conn)
        columns = db_verifier._column_map(conn)
        for index, (json_id, (asset, listing_id)) in enumerate(records.items(), 1):
            if asset not in mappings_by_asset:
                mappings_by_asset[asset] = [row for row in db_verifier._database_price_mappings(db_verifier._load_asset_mappings(asset.lower()))
                                            if row.get("mapping_origin") == "GENERALIZED_PRICE_SCHEMA"]
            context = {"auction_lot": {"asset_listing_id": listing_id}, "_normalized_price_row_cache": cache}
            record = {"ID": json_id, "asset_type": asset}
            for mapping in mappings_by_asset[asset]:
                row = db_verifier._verify_focused_field(conn, run_id, "live_database_sample.json", index, record,
                                                        asset.lower(), mapping, context, tables, columns, False)
                checks.append(_format_qa_result(row))
            if index % 25 == 0 or index == len(records):
                print(f"Validated {index}/{len(records)} listings: {dict(Counter(row['status'] for row in checks))}", flush=True)
    finally:
        conn.close()
    by_asset = []
    for asset in mappings_by_asset:
        rows = [row for row in checks if row["asset_type"] == asset]
        by_asset.append({"asset_type": asset, "listings": len({row["json_id"] for row in rows}), "checks": len(rows),
                         "statuses": dict(Counter(row["status"] for row in rows)),
                         "reasons": dict(Counter(row.get("reason") or row["status"] for row in rows)),
                         "unverified_listings": sorted({row["json_id"] for row in rows if row["status"] != "PASS"})})
    result = {"report_type": "SCHEMA_ALIGNED_PIPELINE_PRICE_VALIDATION", "checked_at_utc": datetime.now(timezone.utc).isoformat(),
              "read_only": True, "production_verifier_functions_used": True, "listings": len(records), "checks": len(checks),
              "price_queries_executed": sum(row["query_executed"] for row in checks),
              "statuses": dict(Counter(row["status"] for row in checks)), "by_asset": by_asset, "results": checks,
              "scope": "Normalized price-row checks only; other QA fields and original source accuracy were not rerun."}
    output = args.run_dir / "pipeline_price_verification.json"
    output.write_text(json.dumps(result, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in result.items() if key != "results"}), flush=True)


if __name__ == "__main__":
    main()
