"""Regenerate only Car's mappings from the supplied CarV2 process workbook."""
import argparse
import json
import re
import sys
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.car_loader import BOOLEAN_FIELDS, REQUIRED_LOOKUP_FIELDS, REQUIRED_TEXT_FIELDS


def build_car_rules(workbook_path, ddl_path):
    ddl = ddl_path.read_text(encoding="utf-8")
    columns = {}
    for table, body in re.findall(r'CREATE TABLE public\."([^"]+)"\s*\((.*?)\n\);', ddl, re.S):
        for line in body.splitlines():
            match = re.match(r'\s*"?(\w+)"?\s+(.+?)\s*,?$', line.strip().rstrip(","))
            if match:
                column, definition = match.groups()
                columns[table, column] = (definition.replace(" NOT NULL", ""), "NOT NULL" not in definition)
    workbook = load_workbook(workbook_path, read_only=True, data_only=True)
    try:
        sheet = workbook["CarV2"]
        mappings, features = [], {}
        required = REQUIRED_LOOKUP_FIELDS | set(REQUIRED_TEXT_FIELDS) | set(BOOLEAN_FIELDS) | {"ID", "asset_type", "source_name", "sale_id", "data_source"}
        for index, (table, column, raw_key, process, *_) in enumerate(sheet.iter_rows(min_row=2, values_only=True), 2):
            if not table or not column:
                continue
            if (table, column) not in columns:
                raise ValueError(f"CarV2 row {index}: {table}.{column} is absent from authoritative DDL")
            db_type, nullable = columns[table, column]
            key = str(raw_key or "").strip()
            source_key = key if re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", key) else None
            leaf = source_key is not None and source_key != "asset_price" and (not column.endswith("_id") or (table, column) == ("SaleEvent", "sale_id"))
            if (table, column) == ("AssetProcessing", "json_id"):
                leaf = True
            if source_key is None:
                source_key = key if "[]" in key or "+" in key else None
            rules = ["source_fidelity"] + (["required"] if source_key in required else [])
            kind = "boolean" if column in BOOLEAN_FIELDS else "string" if column == "year_of_manufacture" or not any(t in db_type for t in ("bigint", "double", "numeric")) else "number"
            mapping = {"source_feature_name": source_key or column, "db_table": table, "db_column": column,
                "db_column_normalized": column, "db_data_type": db_type, "json_key": source_key,
                "json_key_normalized": source_key, "json_data_type": kind if leaf else None,
                "data_type": kind if leaf else db_type, "definition": process, "process": process,
                "restrictions": process, "sample": None, "rules": rules, "severity": "ERROR",
                "source_row": index, "db_nullable": nullable, "nullable": source_key not in required,
                "qa_excluded": not leaf}
            mappings.append(mapping)
            if leaf:
                features[source_key] = {**mapping, "missing_value": {"allowed": source_key not in required, "representation": "null_or_omitted" if source_key not in required else "value_required"},
                    "allowed_values": ["Car"] if source_key == "asset_type" else None,
                    "process_workbook": workbook_path.name, "process_sheet": "CarV2"}
        return {"asset_type": "Car", "source_workbook": workbook_path.name, "source_sheet": "CarV2",
            "process_workbook": workbook_path.name, "process_sheet": "CarV2", "rule_schema": "feature_sot_v1",
            "database_mapping_source": ddl_path.name, "features": features, "mappings": mappings,
            "feature_count": len(features), "mapping_count": len(mappings),
            "loading_policy": {"sale_deduplication": ["source_name_id", "asset_type_id", "sale_id"],
                "lookup_deduplication": "Exact full source tuples, preserving text; never infer missing attributes or reconcile contradictory source semantics.",
                "missing_required_lookup": "Reject unresolved required references; no sentinel or all-null lookup rows.",
                "source_name_options": "Workbook refers to Car SOT options but does not enumerate them; no new allowlist is invented.",
                "asset_price": "One row per price object; keep AssetListing.asset_price_id NULL without a selected/current-price rule."}}
    finally:
        workbook.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workbook", type=Path)
    args = parser.parse_args()
    payload = build_car_rules(args.workbook, ROOT / "verified-barkr-database.sql")
    target = ROOT / "config/sot_feature_rules/car.json"
    target.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"CarV2: {payload['mapping_count']} mappings, {payload['feature_count']} source features -> {target}")
