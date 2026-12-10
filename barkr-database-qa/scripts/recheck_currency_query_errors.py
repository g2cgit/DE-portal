"""Read-only live validation of currency QUERY_ERROR checks in a saved QA run."""
from __future__ import annotations

import argparse
from collections import Counter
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
    checks = []
    for report_path in sorted(args.run_dir.glob("*-report/*_verification_queries.json")):
        report = json.loads(report_path.read_text(encoding="utf-8"))
        templates = {template["query_id"]: template["sql"] for template in report["query_templates"]}
        for row in report["checks"]:
            if row.get("reason") != "QUERY_ERROR":
                continue
            sql = templates[row["sql_template_id"]]
            if row.get("table") != "Currency" or not sql.startswith("SELECT DISTINCT ") or sql.count("row_to_json(ref)") != 1:
                raise ValueError("An error check does not match the expected currency query; review it separately.")
            if set(row["query_parameters"]) != {"asset_listing_id"}:
                raise ValueError("Unexpected query parameters.")
            checks.append((str(report_path.relative_to(args.run_dir)), row, sql))
    if not checks:
        raise SystemExit("No currency QUERY_ERROR checks found in the per-asset reports.")

    config = load_config(PROJECT_ROOT)
    conn = psycopg2.connect(host=config.host, port=config.port, dbname=config.dbname,
                            user=config.user, password=config.password, connect_timeout=5,
                            options="-c default_transaction_read_only=on -c statement_timeout=15000",
                            application_name="barkr_currency_query_recheck")
    conn.autocommit = True
    results, original_replays, corrected_templates = [], {}, {}
    try:
        with conn.cursor() as cur:
            cur.execute("SHOW transaction_read_only")
            if cur.fetchone()[0] != "on":
                raise RuntimeError("Diagnostic connection must be read-only.")
        print(f"Read-only connection established. Rechecking {len(checks)} saved currency errors.", flush=True)
        for number, (source_path, row, sql) in enumerate(checks, start=1):
            asset = row["asset_type"]
            listing_id = row["query_parameters"]["asset_listing_id"]
            if asset not in original_replays:
                try:
                    with conn.cursor() as cur:
                        cur.execute(sql, (listing_id,))
                        cur.fetchall()
                    original_replays[asset] = {"status": "QUERY_SUCCEEDED"}
                except psycopg2.Error as exc:
                    original_replays[asset] = {"status": "QUERY_ERROR", "sqlstate": exc.pgcode,
                                               "message": exc.diag.message_primary}
            corrected_sql = sql.replace("row_to_json(ref)", "to_jsonb(ref)")
            corrected_templates[row["sql_template_id"]] = corrected_sql
            result = {"asset_type": asset, "json_id": row["json_id"], "asset_listing_id": listing_id,
                      "original_qa_result_id": row["qa_result_id"], "field": row["field"],
                      "source_report": source_path, "original_reason": row["reason"]}
            try:
                with conn.cursor() as cur:
                    cur.execute(corrected_sql, (listing_id,))
                    names = [column.name for column in cur.description]
                    fetched = [dict(zip(names, values)) for values in cur.fetchall()]
                issues = []
                if not fetched:
                    issues.append("NO_PRICE_ROWS")
                elif len(fetched) > 1:
                    issues.append("MULTIPLE_DISTINCT_CURRENCY_RESULTS")
                for value in fetched:
                    if value["foreign_key_value"] is None:
                        issues.append("NULL_SOURCE_CURRENCY_ID")
                    elif value["referenced_record_id"] is None:
                        issues.append("ORPHAN_CURRENCY_REFERENCE")
                    elif value["foreign_key_value"] != value["referenced_record_id"]:
                        issues.append("CURRENCY_ID_MISMATCH")
                    code = (value.get("referenced_row") or {}).get("currency_code")
                    if code is None or not str(code).strip():
                        issues.append("MISSING_CURRENCY_CODE")
                result.update(status="PASS" if not issues else "REVIEW_REQUIRED", issues=sorted(set(issues)),
                              currency_results=fetched, corrected_query_succeeded=True)
            except psycopg2.Error as exc:
                result.update(status="QUERY_ERROR", corrected_query_succeeded=False,
                              sqlstate=exc.pgcode, message=exc.diag.message_primary)
            results.append(result)
            if number % 25 == 0 or number == len(checks):
                print(f"Checked {number}/{len(checks)}: {dict(Counter(item['status'] for item in results))}", flush=True)
    finally:
        conn.close()

    by_asset = []
    for asset in dict.fromkeys(row["asset_type"] for row in results):
        asset_rows = [row for row in results if row["asset_type"] == asset]
        by_asset.append({"asset_type": asset, "checks": len(asset_rows),
                         "statuses": dict(Counter(row["status"] for row in asset_rows)),
                         "currencies": dict(Counter(str(value["referenced_row"].get("currency_code"))
                                                    for row in asset_rows for value in row.get("currency_results", [])
                                                    if value.get("referenced_row")))})
    audit = {"report_type": "LIVE_CURRENCY_QUERY_ERROR_RECHECK", "checked_at_utc": datetime.now(timezone.utc).isoformat(),
             "read_only": True, "scope": "Only currency QUERY_ERROR checks from the saved per-asset reports.",
             "original_reports_modified": False, "verifier_code_modified": False,
             "correction_tested": "Replace row_to_json(ref) with to_jsonb(ref) so SELECT DISTINCT can compare referenced rows.",
             "checks": len(results), "statuses": dict(Counter(row["status"] for row in results)),
             "original_query_replays_by_asset": original_replays, "corrected_sql_templates": corrected_templates,
             "by_asset": by_asset, "results": results}
    output = args.run_dir / "live_currency_query_recheck.json"
    output.write_text(json.dumps(audit, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    print(json.dumps({"checks": audit["checks"], "statuses": audit["statuses"], "by_asset": by_asset,
                      "original_replays": original_replays, "audit": str(output)}), flush=True)


if __name__ == "__main__":
    main()
