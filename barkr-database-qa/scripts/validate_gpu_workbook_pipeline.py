"""Exercise GPU storage QA against representative live rows, read-only."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

import psycopg2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.database import load_config
from src.db_verifier import verify_batches
from src.input_validator import InputBatch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    audit = json.loads((args.run_dir / "gpu_workbook_data_review.json").read_text(encoding="utf-8"))
    config = load_config(ROOT)
    conn = psycopg2.connect(host=config.host, port=config.port, dbname=config.dbname, user=config.user,
                            password=config.password, connect_timeout=5,
                            options="-c default_transaction_read_only=on -c statement_timeout=30000",
                            application_name="barkr_gpu_workbook_pipeline_check")
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute('SELECT DISTINCT ON (s.system_type) p.json_id,s.system_type '
                        'FROM public."GPUFeatures" f JOIN public."GPUSystem" s ON s.system_type_id=f.system_type_id '
                        'JOIN public."AssetProcessing" p ON p.asset_listing_id=f.asset_listing_id '
                        'WHERE s.system_type=ANY(%s) ORDER BY s.system_type,f.gpu_id,p.json_id',
                        (["rack", "server", "N/A", "gpu"],))
            selected = [{"ID": str(row[0]), "asset_type": "GPU", "sample_reason": row[1]} for row in cur.fetchall()]
            for price in audit["invalid_currency_price_rows"][:1]:
                cur.execute('SELECT json_id FROM public."AssetProcessing" WHERE asset_listing_id=%s ORDER BY json_id LIMIT 1',
                            (price["asset_listing_id"],))
                row = cur.fetchone()
                if row:
                    selected.append({"ID": str(row[0]), "asset_type": "GPU", "sample_reason": "invalid_currency"})
        selected = list({row["ID"]: row for row in selected}.values())
        result = verify_batches(conn, [InputBatch(Path("gpu_workbook_live_sample.json"), tuple(selected), {"GPU": len(selected)},
                                                 source_available=False, source_name="GOOGLE_CLOUD_SQL")])
    finally:
        conn.close()
    infrastructure = [row for row in result.rows if row["status"] in {"QUERY_ERROR", "NOT_MAPPED", "SKIPPED_DEPENDENCY_FAILURE"}]
    business_checks = [row for row in result.rows if row.get("check_category") == "GPU_WORKBOOK_RULE"]
    system_reads = [row for row in result.rows if row.get("field") == "system_type"]
    placeholder_reads = [row for row in system_reads if row.get("actual_value") in {"N/A", "gpu"}]
    currency_reads = [row for row in result.rows if row.get("field") == "asset_price[].currency" and row.get("actual_value") == "N/A"]
    report = {"checked_at_utc": datetime.now(timezone.utc).isoformat(), "read_only": True, "selected_records": selected,
              "records_found": result.records_found, "checks": len(result.rows),
              "statuses": dict(Counter(row["status"] for row in result.rows)), "infrastructure_errors": infrastructure,
              "storage_only": True, "workbook_business_checks": len(business_checks),
              "placeholder_system_values_retrieved": len(placeholder_reads), "placeholder_currency_values_retrieved": len(currency_reads),
              "results": result.rows}
    report["validation_passed"] = (not infrastructure and result.records_found == len(selected)
                                   and not business_checks and len(placeholder_reads) >= 2 and len(currency_reads) >= 1
                                   and all(row["status"] == "PASS" for row in placeholder_reads + currency_reads))
    output = args.run_dir / "gpu_storage_pipeline_validation.json"
    output.write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key not in {"results", "selected_records", "infrastructure_errors"}}))
    if not report["validation_passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
