"""Refresh GPU QA mappings from the provided GPUV2 workbook and a live schema snapshot."""
import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
from scripts.sync_artwork_process import read_rows
from src.gpu_contract import COUNT_ROWS, QA_EXCLUDED_COLUMNS


def sync(workbook, project, schema_report, sheet_name="GPUV2"):
    destination = project / "config/sot_feature_rules/gpu.json"
    previous_text = destination.read_text(encoding="utf-8")
    previous = json.loads(previous_text)
    schema = json.loads(schema_report.read_text(encoding="utf-8"))["live_schema"]
    columns = {(row["table_name"], row["column_name"]): row for row in schema}
    aliases = {"auction_house": "source_name", "auction_title": "sale_title", "auction_url": "sale_url", "lot_number": "asset_number", "lot_url": "asset_url"}
    old_features = {aliases.get(key, key).casefold(): value for key, value in previous.get("features", {}).items()}
    mappings, features = [], {}
    for row, cells in read_rows(workbook, sheet_name):
        table, column, source, rule = (cells.get(key) for key in "ABCD")
        live = columns.get((table, column))
        excluded = (table, column) in QA_EXCLUDED_COLUMNS
        if live is None and not excluded:
            raise ValueError(f"Workbook destination is absent from live schema: {table}.{column}")
        valid_source = bool(re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*(?:\[\]\.[A-Za-z_][A-Za-z_0-9]*)?", source or ""))
        key = source if valid_source and (not column.endswith("_id") or column in {"sale_id", "json_id"}) else None
        nullable = live["is_nullable"] == "YES" if live else True
        required = not nullable or bool(re.search(r"\brequired\b", rule or "", re.I))
        item = {"db_table": table, "db_column": column, "db_column_normalized": column,
                "db_data_type": live["data_type"] if live else "uuid" if column.endswith("_id") else "numeric", "db_nullable": nullable,
                "json_key": key, "json_key_normalized": key.casefold() if key else None,
                "source_json_key": source, "process": rule, "severity": "ERROR", "rules": ["required"] if required else [],
                "process_workbook": workbook.name, "process_sheet": sheet_name, "process_source_row": row}
        if excluded:
            item.update(json_key=None, json_key_normalized=None, qa_excluded=True,
                        qa_exclusion_reason="Excluded from GPU QA by explicit user instruction. Normalized AssetPrice child rows remain in scope.")
        mappings.append(item)
        if not key or excluded:
            continue
        feature = deepcopy(old_features.get(key.casefold(), {}))
        kind = "integer" if key in COUNT_ROWS else "float" if item["db_data_type"] in {"numeric", "double precision", "real"} else "string"
        old_rules = [entry for entry in feature.get("rules", []) if entry not in {"required", "required_key", "required_value"}]
        if key in COUNT_ROWS:
            old_rules = [entry for entry in old_rules if entry not in {"string", "float", "trimmed", "no_placeholder"}]
            old_rules.append("integer")
        feature.update(item)
        feature.update(source_feature_name=key, data_type=kind, json_data_type=kind,
                       nullable=not required, definition=rule, restrictions=rule,
                       rules=list(dict.fromkeys([*old_rules, *item["rules"]])))
        if key in COUNT_ROWS:
            feature.update(accepts_integer_text=True, accepts_integral_numeric=True)
        if key == "system_type":
            feature["allowed_values"] = ["rack", "server", None]
            feature["null_lookup_policy"] = "REVIEW_REQUIRED"
        features[key.casefold()] = feature
    previous.update(features=features, mappings=mappings, feature_count=len(features), mapping_count=len(mappings),
                    process_workbook=workbook.name, process_sheet=sheet_name, database_mapping_source=workbook.name,
                    process_workbook_sha256=hashlib.sha256(workbook.read_bytes()).hexdigest(),
                    qa_excluded_columns=[f"{table}.{column}" for table, column in sorted(QA_EXCLUDED_COLUMNS)],
                    loading_policy={"source_name_allowlist": "Not supplied in workbook; do not invent an exhaustive source allow-list.",
                                    "current_price_pointer": "Excluded from GPU QA by explicit user instruction.",
                                    "gpu_feature_prices": "rack_price/server_price/gpu_price/total_price excluded by user instruction; normalized AssetPrice checks remain active.",
                                    "system_type": "rack/server only; NULL needs explicit lookup policy. Do not replace N/A or gpu automatically.",
                                    "price_availability": "Workbook does not specify a minimum price-array length; missing-price applicability remains unverified.",
                                    "counts": "Parse integer text and integral numeric values. Validate rack formulas; never recompute or overwrite supplied/stored counts."})
    backup = project.parent / ".tmp/gpu-refactor/gpu_rules_before_gpuv2.json"
    backup.parent.mkdir(parents=True, exist_ok=True)
    if not backup.exists():
        backup.write_text(previous_text, encoding="utf-8")
    destination.write_text(json.dumps(previous, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    index_path = destination.parent / "index.json"
    if index_path.exists():
        index = json.loads(index_path.read_text(encoding="utf-8"))
        index["process_workbooks"] = list(dict.fromkeys([*index.get("process_workbooks", []), workbook.name]))
        index["updated_rule_files"] = list(dict.fromkeys([*index.get("updated_rule_files", []), "gpu.json"]))
        index_path.write_text(json.dumps(index, indent=2) + "\n", encoding="utf-8")
    return {"mappings": len(mappings), "active_fields": len(features), "excluded_columns": previous["qa_excluded_columns"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workbook", type=Path)
    parser.add_argument("schema_report", type=Path)
    parser.add_argument("--sheet", default="GPUV2")
    args = parser.parse_args()
    print(sync(args.workbook, PROJECT_ROOT, args.schema_report, args.sheet))
