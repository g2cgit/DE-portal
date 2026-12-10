"""Read-only schema preflight for active Database QA mappings and join paths."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

import psycopg2

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
from src import db_verifier as verifier
from src.database import load_config
from src.schema_manifest import required_tables_for_asset_types


def type_family(value):
    value = str(value or "").lower()
    if any(token in value for token in ("numeric", "decimal", "double", "real", "float", "int", "number")):
        return "numeric"
    if "bool" in value:
        return "boolean"
    if "date" in value or "timestamp" in value:
        return "date/time"
    if "uuid" in value:
        return "uuid"
    if "json" in value:
        return "json"
    if "array" in value or "[]" in value:
        return "array"
    if any(token in value for token in ("char", "text", "string", "str")):
        return "text"
    return value or None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    config = load_config(PROJECT_ROOT)
    conn = psycopg2.connect(host=config.host, port=config.port, dbname=config.dbname, user=config.user,
                            password=config.password, connect_timeout=5,
                            options="-c default_transaction_read_only=on -c statement_timeout=15000",
                            application_name="barkr_four_asset_schema_preflight")
    conn.autocommit = True

    def select(sql, parameters=()):
        with conn.cursor() as cur:
            cur.execute(sql, parameters)
            names = [column.name for column in cur.description]
            return [dict(zip(names, row)) for row in cur.fetchall()]

    try:
        if select("SHOW transaction_read_only")[0]["transaction_read_only"] != "on":
            raise RuntimeError("Preflight must be read-only.")
        tables = verifier._resolve_table_names(conn)
        columns = select("SELECT table_name,column_name,data_type,is_nullable FROM information_schema.columns WHERE table_schema='public'")
        column_info = {(row["table_name"], row["column_name"]): row for row in columns}
        foreign_keys = select(
            "SELECT src.relname AS source_table, sa.attname AS source_column, dst.relname AS target_table, da.attname AS target_column "
            "FROM pg_constraint con JOIN pg_class src ON src.oid=con.conrelid JOIN pg_class dst ON dst.oid=con.confrelid "
            "JOIN pg_namespace ns ON ns.oid=src.relnamespace "
            "JOIN pg_attribute sa ON sa.attrelid=src.oid AND sa.attnum=con.conkey[1] "
            "JOIN pg_attribute da ON da.attrelid=dst.oid AND da.attnum=con.confkey[1] "
            "WHERE con.contype='f' AND ns.nspname='public' AND array_length(con.conkey,1)=1")
        fk_set = {(row["source_table"], row["source_column"], row["target_table"], row["target_column"]) for row in foreign_keys}
        key_rows = select(
            "SELECT rel.relname AS table_name, con.contype AS constraint_type, pg_get_constraintdef(con.oid) AS definition "
            "FROM pg_constraint con JOIN pg_class rel ON rel.oid=con.conrelid JOIN pg_namespace ns ON ns.oid=rel.relnamespace "
            "WHERE ns.nspname='public' AND con.contype IN ('p','u')")
        indexes = select("SELECT tablename,indexname,indexdef FROM pg_indexes WHERE schemaname='public'")
        assets = []
        for asset in ("artwork", "jewelry", "gpu", "watch"):
            required_tables = required_tables_for_asset_types({asset}, require_full_schema=False)
            missing_tables = [name for name in required_tables if name not in tables]
            requirements, expected_edges, mapping_checks = {}, set(), []

            def require(table, column, purpose):
                requirements.setdefault((table, column), set()).add(purpose)

            def edge(source, column, target, key):
                expected_edges.add((source, column, target, key))
                require(source, column, "foreign-key source")
                require(target, key, "foreign-key target")

            for table, names in {
                "AssetProcessing": ("lot_process_id", "asset_listing_id", "json_id"),
                "AssetListing": ("asset_listing_id", "sale_event_id"),
                "SaleEvent": ("sale_event_id", "asset_type_id"),
                "AssetType": ("asset_type_id", "asset_type"),
                "AssetPrice": ("asset_price_id", "asset_listing_id", "pricing_type_id", "currency_id", "effective_date", "amount", "amount_usd"),
            }.items():
                for name in names:
                    require(table, name, "discovery/context/price query")
            feature = verifier.FEATURE_TABLES[asset]
            require(feature, verifier.FEATURE_PRIMARY_KEYS[feature], "feature primary identifier")
            require(feature, "asset_listing_id", "feature readback identifier")
            edge("AssetProcessing", "asset_listing_id", "AssetListing", "asset_listing_id")
            edge("AssetListing", "sale_event_id", "SaleEvent", "sale_event_id")
            edge("SaleEvent", "asset_type_id", "AssetType", "asset_type_id")
            edge(feature, "asset_listing_id", "AssetListing", "asset_listing_id")
            edge("AssetPrice", "asset_listing_id", "AssetListing", "asset_listing_id")
            exported_mappings = verifier._database_price_mappings(verifier._load_asset_mappings(asset))
            # The runtime verifier skips export-only ID metadata with no JSON key.
            mappings = [mapping for mapping in exported_mappings if mapping.get("json_key")]
            inactive_metadata = [mapping for mapping in exported_mappings if not mapping.get("json_key")]
            for mapping in mappings:
                table = mapping.get("db_table")
                column = mapping.get("db_column_normalized") or mapping.get("db_column")
                require(table, column, "active field mapping")
                live = column_info.get((tables.get(table), column))
                expected_type = mapping.get("db_data_type")
                expected_family = type_family(expected_type)
                actual_family = type_family(live["data_type"]) if live else None
                mapping_checks.append({"field": mapping["json_key"], "table": table, "column": column,
                                       "column_exists": live is not None, "expected_type": expected_type,
                                       "live_type": live["data_type"] if live else None,
                                       "type_compatible": not expected_family or expected_family == actual_family,
                                       "live_nullable": live["is_nullable"] if live else None})
                relationship = verifier._lookup_relationship(asset, table)
                if asset == "artwork" and table == "ArtworkMedium":
                    edge("ArtworkFeatures", "material_id", "ArtworkMaterial", "material_id")
                    edge("ArtworkMaterial", "medium_id", "ArtworkMedium", "medium_id")
                    require("ArtworkFeatures", "asset_listing_id", "bridge query identifier")
                elif relationship:
                    source_table, source_fk, target_pk, business_columns = relationship
                    edge(source_table, source_fk, table, target_pk)
                    for business_column in business_columns:
                        require(table, business_column, "lookup duplicate business key")
                    identifier, _ = verifier._table_identifier(asset, source_table, {"ID": "schema-preflight"}, {})
                    if identifier:
                        require(source_table, identifier, "lookup source identifier")
                else:
                    identifier, _ = verifier._table_identifier(asset, table, {"ID": "schema-preflight"}, {})
                    if identifier:
                        require(table, identifier, "direct field identifier")
                if asset == "artwork" and table == "ArtworkUnit":
                    for dimension in ("depth", "width", "height"):
                        require(feature, dimension, "dimension/unit consistency query")
            missing_columns = [{"table": table, "column": column, "purposes": sorted(purposes)}
                               for (table, column), purposes in requirements.items() if (tables.get(table), column) not in column_info]
            missing_foreign_keys = [{"source_table": source, "source_column": col, "target_table": target, "target_column": key}
                                    for source, col, target, key in sorted(expected_edges)
                                    if (tables.get(source), col, tables.get(target), key) not in fk_set]
            type_mismatches = [row for row in mapping_checks if row["column_exists"] and not row["type_compatible"]]
            relevant = {tables[name] for name in required_tables if name in tables}
            assets.append({"asset_type": asset.title() if asset != "gpu" else "GPU",
                           "status": "MATCHED" if not missing_tables and not missing_columns and not type_mismatches else "MISMATCH",
                           "required_tables": len(required_tables), "active_mappings": len(mappings),
                           "required_columns": len(requirements), "configured_relationships": len(expected_edges),
                           "missing_tables": missing_tables, "missing_columns": missing_columns,
                           "type_mismatches": type_mismatches, "relationships_without_declared_foreign_key": missing_foreign_keys,
                           "mapping_checks": mapping_checks,
                           "inactive_non_query_export_entries": len(inactive_metadata),
                           "inactive_metadata_note": "ID/derived metadata without a JSON key is not executed as a QA field and is excluded from active-schema compatibility.",
                           "primary_and_unique_keys": [row for row in key_rows if row["table_name"] in relevant],
                           "indexes": [row for row in indexes if row["tablename"] in relevant]})

        compile_checks = []
        smoke = args.run_dir / "pipeline_integration_verification.json"
        if smoke.exists():
            seen = set()
            for row in json.loads(smoke.read_text(encoding="utf-8"))["results"]:
                sql = row.get("sql")
                if not sql or sql in seen:
                    continue
                seen.add(sql)
                if not sql.lstrip().upper().startswith("SELECT "):
                    raise ValueError("Only saved SELECT statements may be planned.")
                try:
                    select("EXPLAIN " + sql, tuple(row.get("query_parameters", {}).values()))
                    compile_checks.append({"template": row.get("sql_template_id"), "status": "PASS"})
                except psycopg2.Error as exc:
                    compile_checks.append({"template": row.get("sql_template_id"), "status": "FAIL", "error": exc.diag.message_primary})
        report = {"report_type": "FOUR_ASSET_DATABASE_QA_SCHEMA_PREFLIGHT", "checked_at_utc": datetime.now(timezone.utc).isoformat(),
                  "read_only": True, "qa_mode": "Database QA, including balanced sampling", "assets": assets,
                  "query_templates_checked": len(compile_checks), "query_compile_results": compile_checks,
                  "overall_status": "PASS" if all(row["status"] == "MATCHED" for row in assets) and all(row["status"] == "PASS" for row in compile_checks) else "FAIL",
                  "note": "Schema compatibility does not guarantee every listing has price rows or consistent source data. Absent declared FK constraints are listed separately from query/schema mismatches."}
        output = args.run_dir / "asset_schema_alignment_check.json"
        output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(json.dumps({"overall_status": report["overall_status"], "assets": [{key: row[key] for key in ("asset_type", "status", "required_tables", "active_mappings", "required_columns", "configured_relationships", "missing_tables", "missing_columns", "type_mismatches", "relationships_without_declared_foreign_key")} for row in assets],
                          "query_templates_checked": len(compile_checks), "query_compile_statuses": dict(Counter(row["status"] for row in compile_checks)), "report": str(output)}))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
