"""Refresh WatchV2 mappings while preserving source definitions and rule metadata."""
import argparse
import copy
import json
import re
from pathlib import Path

from sync_artwork_process import read_rows


LOOKUP_TABLES = {"WatchBrandModel", "WatchCaseMaterial", "WatchBandMaterial", "WatchDialColor", "WatchGoldType"}
NULL_POLICY = {
    "basis": "User-approved override of WatchV2 requiredness for Watch attributes",
    "lookups": "Entirely empty group: NULL reference, no lookup row. Partially populated group: resolve/insert its full tuple, preserving supplied values and NULLs.",
    "booleans": "Missing box, papers, gold_present and diamonds remain NULL, never false by default. Supplied values must be integer 0/1.",
    "meaning": "NULL represents missing information, not confirmed absence. No Unknown or all-null lookup sentinel is created.",
    "missing_markers": "Optional attribute strings blank/nan/none/null normalize to NULL, matching existing QA null semantics; original input files remain unchanged.",
}


def sync(path, project):
    destination = project / "config/sot_feature_rules/watch.json"
    rules = json.loads(destination.read_text(encoding="utf-8"))
    ddl = (project / "verified-barkr-database.sql").read_text(encoding="utf-8")
    tables = {m[1]: m[2] for m in re.finditer(r'CREATE TABLE public\."([^"]+)" \((.*?)\n\);', ddl, re.S)}
    mappings = []
    for row, cells in read_rows(path, "WatchV2"):
        table, column, source, process = (cells.get(key) for key in "ABCD")
        definition = re.search(rf'^\s+{re.escape(column)} (.*?)(?:,)?$', tables[table], re.M)
        if not definition:
            raise ValueError(f"Missing schema destination {table}.{column}")
        definition = definition[1]
        dtype = re.split(r" GENERATED| NOT NULL| PRIMARY KEY| REFERENCES| UNIQUE", definition)[0].rstrip(",")
        valid_source = re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*(?:\[\]\.[A-Za-z_][A-Za-z_0-9]*)?", source or "")
        key = source if valid_source and (not column.endswith("_id") or column in {"sale_id", "json_id"}) else None
        nullable = "NOT NULL" not in definition and "PRIMARY KEY" not in definition
        mappings.append({
            "db_table": table, "db_column": column, "db_column_normalized": column,
            "db_data_type": dtype, "db_nullable": nullable,
            "json_key": key, "json_key_normalized": key.lower() if key else None,
            "source_json_key": source, "process": process, "severity": "ERROR",
            "rules": [] if nullable else ["required"],
            "process_workbook": path.name, "process_sheet": "WatchV2", "process_source_row": row,
        })
        if table in LOOKUP_TABLES and key:
            mappings[-1].update(source_nullable=True, rules=[], loading_policy="NULL_REFERENCE_FOR_EMPTY_SOURCE_GROUP")
    aliases = {"auction_house": "source_name", "auction_title": "sale_title", "auction_url": "sale_url", "lot_number": "asset_number", "lot_url": "asset_url"}
    existing = {aliases.get(k, k): v for k, v in rules["features"].items()}
    features = {}
    for mapping in mappings:
        key = mapping["json_key"]
        if not key or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", key):
            continue
        dtype = mapping["db_data_type"]
        kind = "integer" if dtype in {"integer", "bigint"} else "float" if dtype in {"numeric", "double precision"} else "string"
        feature = copy.deepcopy(existing.get(key, {}))
        # The current process workbook calls for direct text mapping, not the
        # trimming rule attached to strings by the older SOT generator.
        previous_rules = [rule for rule in feature.get("rules", [kind]) if rule not in {"trimmed", "required", "required_key", "required_value"}]
        if key == "ID":
            previous_rules = ["uuid", "unique", "source_fidelity", "trimmed"]
        if key == "case_size":
            previous_rules = [rule for rule in previous_rules if rule != "non_negative"]
        feature.update(mapping)
        feature.update(source_feature_name=key, data_type=feature.get("data_type", kind),
                       json_data_type=feature.get("json_data_type", kind), nullable=mapping.get("source_nullable", mapping["db_nullable"]),
                       rules=list(dict.fromkeys([*previous_rules, *mapping["rules"]])))
        feature["missing_value"] = {"allowed": feature["nullable"], "representation": "null_or_omitted" if feature["nullable"] else "value_required"}
        features[key.lower()] = feature
    rules.update(features=features, mappings=mappings, mapping_count=len(mappings), feature_count=len(features),
                 process_workbook=path.name, process_sheet="WatchV2", database_mapping_source=path.name,
                 loading_policy={**NULL_POLICY,
                                 "enum_limit": "WatchV2 specifies condition options but does not supply exhaustive source_name, pricing_type or data_source option lists. Preserve supplied values; exhaustive validation awaits those lists."})
    destination.write_text(json.dumps(rules, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    index_path = destination.parent / "index.json"
    if index_path.exists():
        index = json.loads(index_path.read_text(encoding="utf-8"))
        index["process_workbooks"] = [path.name if name in {"Watch process.xlsx", "Watch process (1).xlsx", "Watch (1).xlsx"} else name
                                      for name in index.get("process_workbooks", [])]
        index["updated_rule_files"] = list(dict.fromkeys([*index.get("updated_rule_files", []), "watch.json"]))
        index_path.write_text(json.dumps(index, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Updated {len(mappings)} Watch mappings from {path.name}:WatchV2")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("workbook", type=Path)
    args = parser.parse_args()
    sync(args.workbook, Path(__file__).resolve().parents[1])
