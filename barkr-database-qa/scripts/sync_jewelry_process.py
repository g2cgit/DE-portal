"""Refresh Jewelry mappings from JewelryV2 without modifying the workbook."""
import argparse
import copy
import json
import re
from pathlib import Path

from sync_artwork_process import read_rows


OPTIONAL_JEWELRY_FKS = {
    "brand_identifier_id", "model_identifier_id", "collection_identifier_id", "country_id",
    "primary_id", "gemstone_id", "diamond_id", "pearl_id", "enamel_id",
}
NULL_LOOKUP_POLICY = {
    "basis": "User-approved override of workbook required lookup references",
    "empty_group": "Store NULL in JewelryFeatures lookup FK when all source attributes in that group are absent/null; do not create a sentinel lookup row.",
    "partial_group": "Resolve/insert the full supplied attribute tuple, preserving its NULL values.",
    "validation": "Non-null values still require type validation and exact readback; NULL means missing information, not confirmed absence.",
}


def sync(path, project):
    destination = project / "config/sot_feature_rules/jewelry.json"
    rules = json.loads(destination.read_text(encoding="utf-8"))
    ddl = (project / "verified-barkr-database.sql").read_text(encoding="utf-8")
    tables = {m[1]: m[2] for m in re.finditer(r'CREATE TABLE public\."([^"]+)" \((.*?)\n\);', ddl, re.S)}
    mappings = []
    for row, cells in read_rows(path, "JewelryV2"):
        table, column, source, process = (cells.get(key) for key in "ABCD")
        definition = re.search(rf'^\s+{re.escape(column)} (.*?)(?:,)?$', tables[table], re.M)
        if not definition:
            raise ValueError(f"Missing schema destination {table}.{column}")
        definition = definition[1]
        dtype = re.split(r" GENERATED| NOT NULL| PRIMARY KEY| REFERENCES| UNIQUE", definition)[0].rstrip(",")
        key = source if source != "\u2014" and (not column.endswith("_id") or column in {"sale_id", "json_id"}) else None
        mappings.append({"db_table": table, "db_column": column, "db_column_normalized": column,
            "db_data_type": dtype, "db_nullable": "NOT NULL" not in definition and "PRIMARY KEY" not in definition,
            "json_key": key, "json_key_normalized": key.lower() if key else None, "source_json_key": source,
            "process": process, "severity": "ERROR", "process_workbook": path.name,
            "process_sheet": "JewelryV2", "process_source_row": row})
        if table == "JewelryFeatures" and column in OPTIONAL_JEWELRY_FKS:
            mappings[-1].update(db_nullable=True, loading_policy="NULL_REFERENCE_FOR_EMPTY_SOURCE_GROUP")
    aliases = {"auction_house": "source_name", "auction_title": "sale_title", "auction_url": "sale_url", "lot_number": "asset_number", "lot_url": "asset_url"}
    existing = {}
    for oldkey, feature in rules["features"].items():
        key = feature.get("json_key") or oldkey
        existing[aliases.get(key, key)] = feature
    features = {}
    for mapping in mappings:
        key = mapping["json_key"]
        if not key or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", key):
            continue
        dtype = mapping["db_data_type"]
        kind = "integer" if dtype in {"integer", "bigint"} else "float" if dtype in {"numeric", "double precision"} else "string"
        feature = copy.deepcopy(existing.get(key, {}))
        feature.update(mapping)
        feature.update(source_feature_name=key, data_type=feature.get("data_type", kind),
                       json_data_type=feature.get("json_data_type", kind))
        if not feature.get("rules"):
            feature.update(nullable=mapping["db_nullable"], rules=[kind], allowed_values=None)
        features[key.lower()] = feature
    rules.update(features=features, mappings=mappings, mapping_count=len(mappings), feature_count=len(features),
        process_workbook=path.name, process_sheet="JewelryV2", database_mapping_source=path.name,
        null_lookup_policy=NULL_LOOKUP_POLICY)
    destination.write_text(json.dumps(rules, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Updated {len(mappings)} Jewelry mappings from {path.name}:JewelryV2")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("workbook", type=Path)
    args = parser.parse_args()
    sync(args.workbook, Path(__file__).resolve().parents[1])
