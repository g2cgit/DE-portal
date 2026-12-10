"""Compare GPUV2 schema and rules with the live database using read-only queries."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

import psycopg2

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
from src.database import load_config
from src.gpu_contract import COUNT_ROWS, evaluate_gpu_contract, classify_schema_rows
from src.schema_manifest import required_tables_for_asset_types
from sync_artwork_process import read_rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workbook", type=Path)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--sheet", default="GPUV2")
    args = parser.parse_args()
    workbook_rows = [{"row": row, "table": cells["A"], "column": cells["B"], "json_key": cells.get("C"), "rule": cells.get("D")}
                     for row, cells in read_rows(args.workbook, args.sheet)]
    config = load_config(PROJECT_ROOT)
    conn = psycopg2.connect(host=config.host, port=config.port, dbname=config.dbname, user=config.user,
                            password=config.password, connect_timeout=5,
                            options="-c default_transaction_read_only=on -c statement_timeout=30000",
                            application_name="barkr_gpu_workbook_review")
    conn.autocommit = True

    def select(sql, parameters=()):
        with conn.cursor() as cur:
            cur.execute(sql, parameters)
            names = [item.name for item in cur.description]
            return [dict(zip(names, values)) for values in cur.fetchall()]

    try:
        schema = select("SELECT table_name,column_name,data_type,is_nullable FROM information_schema.columns WHERE table_schema='public' AND table_name=ANY(%s)",
                        (list(required_tables_for_asset_types({"gpu"}, require_full_schema=False)),))
        sql = (
            'WITH price_counts AS (SELECT price.asset_listing_id,COUNT(*) AS price_rows FROM public."AssetPrice" price '
            'WHERE price.asset_listing_id IN (SELECT asset_listing_id FROM public."GPUFeatures") GROUP BY price.asset_listing_id), '
            'processing AS (SELECT p.asset_listing_id,MIN(p.data_source_id) AS data_source_id FROM public."AssetProcessing" p '
            'WHERE p.asset_listing_id IN (SELECT asset_listing_id FROM public."GPUFeatures") GROUP BY p.asset_listing_id) '
            'SELECT f.gpu_id,f.asset_listing_id,f.gpu_manufacturer_id,f.gpu_model_id,f.system_type_id, '
            'sys.system_type,f.rack_count,f.server_per_rack,f.server_count,f.gpu_per_rack,f.gpu_per_server,f.gpu_count, '
            'src.source_name,man.gpu_manufacturer,model.gpu_model,at.asset_type,ds.data_source, '
            'COALESCE(pc.price_rows,0) AS price_rows '
            'FROM public."GPUFeatures" f '
            'LEFT JOIN public."GPUSystem" sys ON sys.system_type_id=f.system_type_id '
            'LEFT JOIN public."GPUManufacturer" man ON man.gpu_manufacturer_id=f.gpu_manufacturer_id '
            'LEFT JOIN public."GPUModel" model ON model.gpu_model_id=f.gpu_model_id '
            'LEFT JOIN public."AssetListing" listing ON listing.asset_listing_id=f.asset_listing_id '
            'LEFT JOIN public."SaleEvent" sale ON sale.sale_event_id=listing.sale_event_id '
            'LEFT JOIN public."Source" src ON src.source_name_id=sale.source_name_id '
            'LEFT JOIN public."AssetType" at ON at.asset_type_id=sale.asset_type_id '
            'LEFT JOIN price_counts pc ON pc.asset_listing_id=f.asset_listing_id '
            'LEFT JOIN processing p ON p.asset_listing_id=f.asset_listing_id '
            'LEFT JOIN public."DataSource" ds ON ds.data_source_id=p.data_source_id ORDER BY f.gpu_id'
        )
        data = select(sql)
        currencies = select(
            'SELECT cur.currency_code,COUNT(*) AS price_rows FROM public."AssetPrice" price '
            'JOIN public."GPUFeatures" f ON f.asset_listing_id=price.asset_listing_id '
            'LEFT JOIN public."Currency" cur ON cur.currency_id=price.currency_id GROUP BY cur.currency_code')
        invalid_currencies = select(
            'SELECT price.asset_price_id,price.asset_listing_id,price.currency_id,cur.currency_code '
            'FROM public."AssetPrice" price JOIN public."GPUFeatures" f ON f.asset_listing_id=price.asset_listing_id '
            'LEFT JOIN public."Currency" cur ON cur.currency_id=price.currency_id '
            "WHERE cur.currency_code IS NULL OR cur.currency_code !~ '^[A-Z]{3}$'")
        duplicate_prices = select(
            'SELECT price.asset_listing_id,price.pricing_type_id,price.currency_id,COUNT(*) AS matching_rows '
            'FROM public."AssetPrice" price WHERE price.asset_listing_id IN (SELECT asset_listing_id FROM public."GPUFeatures") '
            'GROUP BY price.asset_listing_id,price.pricing_type_id,price.currency_id HAVING COUNT(*)>1')
    finally:
        conn.close()
    columns = {(row["table_name"], row["column_name"]) for row in schema}
    absent = [row for row in workbook_rows if (row["table"], row["column"]) not in columns]
    issues, evaluated, populated = [], Counter(), Counter()
    for item in data:
        for field in COUNT_ROWS:
            populated[field] += item.get(field) is not None
        for check in evaluate_gpu_contract(item):
            evaluated[check["check_id"]] += 1
            if check["status"] != "PASS":
                issues.append({"gpu_id": item["gpu_id"], "asset_listing_id": str(item["asset_listing_id"]),
                               "source_name": item["source_name"], **check})
    report = {"report_type": "GPU_WORKBOOK_AND_LIVE_DATA_REVIEW", "checked_at_utc": datetime.now(timezone.utc).isoformat(),
              "read_only": True, "workbook": str(args.workbook.resolve()), "workbook_sha256": hashlib.sha256(args.workbook.read_bytes()).hexdigest(),
              "sheet": args.sheet, "workbook_rows": workbook_rows, "live_schema": schema,
              **classify_schema_rows(workbook_rows, schema),
              "absent_workbook_columns": absent, "gpu_feature_rows": len(data),
              "system_types": dict(Counter(str(row["system_type"]) for row in data)),
              "sources": dict(Counter(str(row["source_name"]) for row in data)),
              "gpu_listings_without_price_rows": sum(row["price_rows"] == 0 for row in data),
              "gpu_count_fields_with_values": dict(populated), "rule_checks_evaluated": dict(evaluated),
              "issue_counts": dict(Counter(row["check_id"] for row in issues)), "issues": issues,
              "currencies": currencies, "invalid_currency_price_rows": invalid_currencies,
              "duplicate_price_business_keys": duplicate_prices,
              "required_lookup_value_review": {field: {"empty_values": sum(row.get(field) is None or str(row.get(field)).strip() == "" for row in data),
                                                       "placeholder_labels_requiring_source_review": dict(Counter(str(row[field]) for row in data if row.get(field) in {"N/A", "Unknown"}))}
                                               for field in ("gpu_manufacturer", "gpu_model")},
              "policy_gaps": ["The workbook refers to a source_name allow-list but does not supply its complete values. No allow-list was invented.",
                              "The workbook does not establish a minimum number of AssetPrice rows. Missing price applicability cannot be inferred.",
                              "NULL system_type with a required system_type_id needs a business policy; N/A and gpu are not the workbook's declared enum."]}
    output = args.run_dir / "gpu_workbook_data_review.json"
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
    print(json.dumps({key: report[key] for key in ("gpu_feature_rows", "schema_status", "blocking_missing_workbook_columns", "ignored_workbook_columns", "system_types", "gpu_listings_without_price_rows", "gpu_count_fields_with_values", "issue_counts", "currencies")}))


if __name__ == "__main__":
    main()
