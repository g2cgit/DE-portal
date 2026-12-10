import json
import re
import argparse
from datetime import date, datetime
from pathlib import Path
from typing import Any

from openpyxl import load_workbook


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DOWNLOADS_DIR = Path.home() / "Downloads"
DEFAULT_WORKBOOKS = [
    DOWNLOADS_DIR / "Artwork.xlsx",
    DOWNLOADS_DIR / "Watch.xlsx",
    DOWNLOADS_DIR / "Jewelry (1).xlsx",
    DOWNLOADS_DIR / "card.xlsx",
    DOWNLOADS_DIR / "jet.xlsx",
    DOWNLOADS_DIR / "Memorabilia.xlsx",
]
DEFAULT_PROCESS_WORKBOOKS = [
    DOWNLOADS_DIR / "ARTWORK PROCESS.xlsx",
    DOWNLOADS_DIR / "Watch process.xlsx",
    DOWNLOADS_DIR / "Jewelry_process.xlsx",
    DOWNLOADS_DIR / "card process.xlsx",
    DOWNLOADS_DIR / "jet process.xlsx",
    DOWNLOADS_DIR / "Memorabili_process.xlsx",
]
OUTPUT_DIR = PROJECT_ROOT / "config" / "sot_feature_rules"
SCHEMA_PATH = PROJECT_ROOT / "verified-barkr-database.sql"

PROCESS_FEATURE_ALIASES = {
    ("jewelry", "diamond_flouresence"): "diamond_fluorescence",
}

# Source-specific QA exceptions that permit an explicit JSON null while still
# requiring the key to be present. These do not change database nullability.
EXPLICIT_NULLABLE_FEATURES = {
    ("card", "sale_id"),
    ("watch", "band_material"),
    ("watch", "brand"),
    ("watch", "case_material"),
    ("watch", "dial_color"),
    ("watch", "gold_type"),
    ("watch", "model"),
    ("jet", "sale_id"),
    ("jet", "location"),
    ("jet", "type"),
    ("jet", "manufacture_year"),
    ("jet", "delivery_year"),
    ("jet", "engine_model_and_manufacturer"),
    ("jet", "engine_maintenance_and_programs"),
    ("jet", "country_of_registration"),
    ("jet", "airframe_time"),
    ("jet", "ah_bp_price"),
    ("jet", "ah_price"),
    ("jet", "ah_bp_price_usd"),
    ("jet", "ah_price_usd"),
    # Memorabilia auction values are legitimately absent when a listing has
    # estimates only, a realized price only, or no converted USD value. The
    # verified PostgreSQL columns are nullable. release_year is likewise
    # nullable for non-Pop-Culture records.
    ("memorabilia", "ah_low_estimate"),
    ("memorabilia", "ah_high_estimate"),
    ("memorabilia", "ah_bp_price"),
    ("memorabilia", "ah_low_estimate_usd"),
    ("memorabilia", "ah_high_estimate_usd"),
    ("memorabilia", "ah_bp_price_usd"),
    ("memorabilia", "ah_price"),
    ("memorabilia", "ah_price_usd"),
    ("memorabilia", "release_year"),
}

ASSET_SHEETS = [
    "Artwork",
    "Watch",
    "Jewelry",
    "Card",
    "Car",
    "Memorabilia",
    "GPU",
    "Jet",
    "Auction_Metadata",
    "Lot_Metadata",
    "Process_Metadata",
    "Artwork_Features",
    "Watch_Features",
    "Diamond_Features",
    "Jewelry_Features",
    "Card_Features",
    "Memorabilia_Features",
    "Cars_Features",
    "Jet_Features",
    "GPU_Features",
    "GPU_System",
    "Proposed GPU_System Features",
]


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate SOT feature QA rules from the Barkr source workbook.")
    parser.add_argument(
        "--workbook",
        type=Path,
        action="append",
        help="Path to an SOT workbook. Repeat for multiple workbooks. Defaults to the four asset workbooks in Downloads.",
    )
    parser.add_argument(
        "--process-workbook",
        type=Path,
        action="append",
        help="Path to a DB process/parsing workbook. Repeat for multiple assets.",
    )
    args = parser.parse_args()

    workbook_paths = args.workbook or DEFAULT_WORKBOOKS
    process_workbook_paths = args.process_workbook
    if process_workbook_paths is None:
        process_workbook_paths = [path for path in DEFAULT_PROCESS_WORKBOOKS if path.exists()]
    missing = [path for path in [*workbook_paths, *process_workbook_paths] if not path.exists()]
    if missing:
        parser.error("Workbook not found: " + ", ".join(str(path) for path in missing))

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    generated_files = []
    for workbook_path in workbook_paths:
        workbook = load_workbook(workbook_path, data_only=True)
        for worksheet in workbook.worksheets:
            headers = [normalize_header(cell.value) for cell in worksheet[1]]
            if "key_feature" not in headers and "feature" not in headers and "db_column" not in headers:
                continue
            payload = build_asset_rules(workbook_path, worksheet)
            output_path = OUTPUT_DIR / f"{normalize_key(str(payload['asset_type']))}.json"
            payload = merge_with_existing_mappings(output_path, payload)
            output_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            generated_files.append(output_path.name)

    db_nullability = load_db_nullability(SCHEMA_PATH)
    for workbook_path in process_workbook_paths:
        workbook = load_workbook(workbook_path, data_only=True)
        for worksheet in workbook.worksheets:
            headers = [normalize_header(cell.value) for cell in worksheet[1]]
            if "db_column" not in headers:
                continue
            process_payload = build_asset_rules(workbook_path, worksheet)
            output_path = OUTPUT_DIR / f"{normalize_key(str(process_payload['asset_type']))}.json"
            if not output_path.exists():
                raise FileNotFoundError(f"Feature rules must be generated before process rules: {output_path}")
            payload = json.loads(output_path.read_text(encoding="utf-8"))
            payload = merge_process_rules(payload, process_payload, db_nullability)
            output_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            generated_files.append(output_path.name)

    all_rule_files = sorted(path.name for path in OUTPUT_DIR.glob("*.json") if path.name != "index.json")
    known_source_workbooks = [path.name for path in DEFAULT_WORKBOOKS if path.exists()]
    known_process_workbooks = [path.name for path in DEFAULT_PROCESS_WORKBOOKS if path.exists()]
    index_payload = {
        "source_workbooks": list(dict.fromkeys([*known_source_workbooks, *(path.name for path in workbook_paths)])),
        "process_workbooks": list(dict.fromkeys([*known_process_workbooks, *(path.name for path in process_workbook_paths)])),
        "updated_rule_files": sorted(set(generated_files)),
        "asset_rule_files": all_rule_files,
        "asset_count": len(all_rule_files),
    }
    (OUTPUT_DIR / "index.json").write_text(json.dumps(index_payload, indent=2) + "\n", encoding="utf-8")
    print(f"Created {len(generated_files)} SOT feature rule files in {OUTPUT_DIR}")
    return 0


def build_asset_rules(workbook_path: Path, worksheet) -> dict[str, Any]:
    headers = [normalize_header(cell.value) for cell in worksheet[1]]
    header_map = {name: index for index, name in enumerate(headers) if name}
    if "db_column" in header_map:
        return build_db_guide_asset_rules(workbook_path, worksheet, header_map)
    features = {}

    for row_number, row in enumerate(worksheet.iter_rows(min_row=2, values_only=True), start=2):
        raw_key = first_value(row, header_map, ["key_feature", "feature"])
        if not raw_key:
            continue
        feature_key = normalize_feature_name(str(raw_key))
        if not feature_key:
            continue
        data_type = clean_text(first_value(row, header_map, ["data_type", "data"]))
        definition = clean_text(first_value(row, header_map, ["definition", "description"]))
        sample = first_value(row, header_map, ["sample", "sample_value"])
        process = clean_text(first_value(row, header_map, ["process", "process_column", "process_parsing", "parsing"]))
        restrictions = clean_text(first_value(row, header_map, ["restrictions", "restricted_options", "remarks"]))
        rule_text = " ".join(text for text in (definition, process, restrictions) if text)
        data_type_text = (data_type or "").lower()
        nullable = "or null" in data_type_text or bool(re.search(r"\boptional\s*\[", data_type_text))
        default_value = infer_default_value(rule_text)
        rules = infer_feature_rules(worksheet.title, feature_key, data_type, rule_text, nullable, default_value)
        minimum, maximum = infer_numeric_range(feature_key, rule_text)

        features[feature_key] = {
            "source_feature_name": clean_text(raw_key),
            "json_key": clean_text(raw_key),
            "json_key_normalized": feature_key,
            "json_data_type": data_type,
            "data_type": data_type,
            "definition": definition,
            "process": process,
            "sample": serialize_value(sample),
            "restrictions": restrictions,
            "nullable": nullable,
            "missing_value": {
                "allowed": nullable,
                "representation": "null_or_omitted" if nullable else (f"default:{default_value}" if default_value is not None else "value_required"),
            },
            "default_value": default_value,
            "allowed_values": infer_allowed_values(worksheet.title, feature_key),
            "minimum": minimum,
            "maximum": maximum,
            "rules": rules,
            "severity": "ERROR",
            "source_row": row_number,
        }

    return {
        "asset_type": worksheet.title.replace("_Features", "").replace("_Metadata", " Metadata"),
        "source_workbook": workbook_path.name,
        "source_sheet": worksheet.title,
        "rule_schema": "feature_sot_v1",
        "features": features,
        "feature_count": len(features),
    }


def merge_with_existing_mappings(output_path: Path, payload: dict[str, Any]) -> dict[str, Any]:
    if not output_path.exists():
        return payload
    existing = json.loads(output_path.read_text(encoding="utf-8"))
    mappings = existing.get("mappings")
    if isinstance(mappings, list) and mappings:
        payload["mappings"] = mappings
        payload["mapping_count"] = len(mappings)
        payload["database_mapping_source"] = existing.get("database_mapping_source") or existing.get("source_workbook")
    return payload


def merge_process_rules(
    payload: dict[str, Any],
    process_payload: dict[str, Any],
    db_nullability: dict[tuple[str, str], bool],
) -> dict[str, Any]:
    features = payload.get("features", {})
    process_mappings = process_payload.get("mappings", [])
    if normalize_key(str(payload.get("asset_type") or "")) == "memorabilia":
        process_mappings = normalize_memorabilia_mappings(process_mappings)
    for mapping in process_mappings:
        json_key = mapping.get("json_key")
        if not is_real_source_value(json_key):
            continue
        process_feature_key = normalize_feature_name(json_key)
        feature_key = PROCESS_FEATURE_ALIASES.get(
            (normalize_key(str(payload.get("asset_type") or "")), process_feature_key),
            process_feature_key,
        )
        uses_process_alias = feature_key != process_feature_key
        if feature_key not in features and mapping.get("db_column_normalized") == "creation_year_end":
            feature_key = "creation_year_end"
        feature = features.get(feature_key)
        if not isinstance(feature, dict):
            feature = {
                "source_feature_name": json_key,
                "json_key": json_key,
                "json_key_normalized": process_feature_key,
                "json_data_type": mapping.get("json_data_type"),
                "data_type": mapping.get("data_type"),
                "definition": mapping.get("definition"),
                "process": mapping.get("definition"),
                "sample": mapping.get("sample"),
                "restrictions": mapping.get("restrictions"),
                "nullable": False,
                "missing_value": {"allowed": False, "representation": "value_required"},
                "default_value": None,
                "allowed_values": infer_allowed_values(str(payload.get("asset_type") or ""), feature_key),
                "minimum": None,
                "maximum": None,
                "rules": list(mapping.get("rules") or []),
                "severity": mapping.get("severity") or "ERROR",
                "source_row": mapping.get("source_row"),
            }
            features[feature_key] = feature

        table = mapping.get("db_table")
        column = mapping.get("db_column")
        process = mapping.get("definition") or mapping.get("restrictions") or ""
        db_nullable = db_nullability.get((str(table), str(column)), True)
        process_allows_null = db_nullable and allows_null_from_process(process)
        explicit_nullable = (
            normalize_key(str(payload.get("asset_type") or "")),
            feature_key,
        ) in EXPLICIT_NULLABLE_FEATURES
        nullable = bool(feature.get("nullable") or process_allows_null or explicit_nullable)
        # A missing JSON key reaches the loader as None, so every nullable
        # destination accepts omission as the same state as explicit JSON null.
        missing_allowed = db_nullable and nullable

        rules = [rule for rule in feature.get("rules", []) if rule not in {"required_key", "required_value"}]
        if not missing_allowed:
            rules.insert(0, "required_key")
        if not nullable:
            insert_at = 1 if rules and rules[0] == "required_key" else 0
            rules.insert(insert_at, "required_value")
        if "normalize" in process.lower() and "uppercase" in process.lower():
            rules.append("normalize_uppercase")

        mapping_rules = [rule for rule in mapping.get("rules", []) if rule != "required"]
        if not nullable:
            mapping_rules.append("required")
        mapping["rules"] = list(dict.fromkeys(mapping_rules))

        process_updates = {
                "db_table": table,
                "db_column": column,
                "db_column_normalized": mapping.get("db_column_normalized"),
                "db_data_type": mapping.get("db_data_type"),
                "process": process,
                "process_workbook": process_payload.get("source_workbook"),
                "process_sheet": process_payload.get("source_sheet"),
                "process_source_row": mapping.get("source_row"),
                "db_nullable": db_nullable,
                "nullable": nullable,
                "missing_value": {
                    "allowed": missing_allowed,
                    "representation": "null_or_omitted" if missing_allowed else ("null" if nullable else "value_required"),
                },
                "rules": list(dict.fromkeys(rules)),
            }
        if uses_process_alias:
            process_updates.update(
                {
                    "json_key": json_key,
                    "json_key_normalized": process_feature_key,
                }
            )
        feature.update(process_updates)

    payload["process_workbook"] = process_payload.get("source_workbook")
    payload["process_sheet"] = process_payload.get("source_sheet")
    payload["mappings"] = process_mappings
    payload["mapping_count"] = len(process_mappings)
    payload["feature_count"] = len(features)
    return payload


def normalize_memorabilia_mappings(mappings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep workbook provenance while reconciling it with the verified physical schema."""
    text_overrides = {
        ("MemorabiliaCondition", "condition"),
        ("MemorabiliaPlayer", "player"),
        ("MemorabiliaFranchise", "franchise"),
    }
    for mapping in mappings:
        destination = (mapping.get("db_table"), mapping.get("db_column_normalized") or mapping.get("db_column"))
        if destination in text_overrides:
            mapping["workbook_db_data_type"] = mapping.get("db_data_type")
            mapping["db_data_type"] = "character varying(255)"
            mapping["schema_override_reason"] = (
                "The verified database DDL defines this business-value column as character varying(255)."
            )
        if (
            mapping.get("db_table") == "MemorabiliaAutomobiliaType"
            and (mapping.get("db_column_normalized") or mapping.get("db_column")) == "auto_memorabilia_type"
            and normalize_feature_name(str(mapping.get("json_key") or "")) == "memorabilia_type"
        ):
            mapping["qa_excluded"] = True
            mapping["exclusion_reason"] = (
                "memorabilia_type selects the Sports, Automotive, or Pop Culture branch; "
                "auto_memorabilia_type is supplied only by the auto_memorabilia_type JSON field."
            )
    return mappings


def load_db_nullability(path: Path) -> dict[tuple[str, str], bool]:
    if not path.exists():
        return {}
    result: dict[tuple[str, str], bool] = {}
    current_table: str | None = None
    for line in path.read_text(encoding="utf-8").splitlines():
        table_match = re.match(r'^CREATE TABLE public\."([^"]+)" \($', line)
        if table_match:
            current_table = table_match.group(1)
            continue
        if current_table and line == ");":
            current_table = None
            continue
        if not current_table:
            continue
        column_match = re.match(r'^\s+"?([A-Za-z_][A-Za-z0-9_]*)"?\s+(.+?)(?:,)?$', line)
        if column_match:
            column, definition = column_match.groups()
            result[(current_table, column)] = "NOT NULL" not in definition.upper()
    return result


def allows_null_from_process(process: str) -> bool:
    text = (process or "").lower()
    return any(
        token in text
        for token in (
            "map null",
            "map json null",
            "preserve null",
            "null only if",
            "null if permitted",
            "null where permitted",
            "sql null",
        )
    )


def allows_missing_from_process(process: str) -> bool:
    text = (process or "").lower()
    return allows_null_from_process(process) and ("missing" in text or "absent" in text)


def infer_feature_rules(
    asset_type: str,
    feature_key: str,
    data_type: str | None,
    rule_text: str,
    nullable: bool,
    default_value: Any,
) -> list[str]:
    type_text = (data_type or "").lower()
    text = rule_text.lower()
    rules = ["required_key", "source_fidelity"]
    if not nullable:
        rules.append("required_value")
    if feature_key == "id":
        rules.extend(["uuid", "unique"])
    if "string" in type_text or "srting" in type_text:
        rules.extend(["string", "trimmed", "no_placeholder"])
    if "list of strings" in type_text:
        rules.append("string_or_string_list")
    if feature_key.endswith("_url") or feature_key == "image_url":
        rules.append("url")
    if feature_key == "currency":
        rules.append("currency_code")
    if "yyyy-mm-dd" in type_text:
        rules.append("date_yyyy_mm_dd")
    if "integer" in type_text:
        rules.extend(["numeric", "integer"])
    if "float" in type_text:
        rules.extend(["numeric", "float"])
    if "bool" in type_text:
        rules.append("boolean")
    if "1 or 0" in type_text or ("binary indicator" in text and "1 for" in text and "0 for" in text):
        rules.append("binary_integer")
    if any(token in feature_key for token in ["price", "estimate", "length", "width", "height", "weight", "carat", "diameter", "size", "quantity", "count", "karats"]):
        rules.append("non_negative")
    if "exclude the currency" in text:
        rules.append("no_currency_symbol")
    if "year" in feature_key or feature_key in {"artist_birth", "artist_death"}:
        rules.append("realistic_year")
    if infer_allowed_values(asset_type, feature_key):
        rules.append("allowed_values")
    minimum, maximum = infer_numeric_range(feature_key, rule_text)
    if minimum is not None or maximum is not None:
        rules.append("numeric_range")
    if feature_key == "asset_type":
        rules.append("asset_type_match")
    if default_value is not None:
        rules.append("default_when_missing_source")
    return list(dict.fromkeys(rules))


def infer_default_value(text: str) -> Any:
    match = re.search(r"default\s+to\s+[\"']?([^\"'.,;]+)", text, flags=re.IGNORECASE)
    if not match:
        return None
    value = match.group(1).strip()
    return value.lower() if value.lower() in {"yes", "no", "true", "false"} else value


def infer_allowed_values(asset_type: str, feature_key: str) -> list[str] | None:
    asset = normalize_key(asset_type).removesuffix("_features")
    configured = {
        ("artwork", "asset_type"): ["Artwork"],
        ("watch", "asset_type"): ["Watch"],
        ("jewelry", "asset_type"): ["Jewelry"],
        ("card", "asset_type"): ["Card"],
        ("jet", "asset_type"): ["Jet"],
        ("memorabilia", "asset_type"): ["Memorabilia"],
        ("memorabilia", "memorabilia_type"): ["Sports", "Automotive", "Pop Culture"],
        ("artwork", "medium"): ["painting", "drawing", "prints", "photographs", "sculpture", "ceramics", "furniture", "decorative arts", "mixed media"],
        ("artwork", "unit"): ["mm", "cm", "in"],
        ("artwork", "signed"): ["yes", "no"],
        ("artwork", "dated"): ["yes", "no"],
        ("artwork", "titled"): ["yes", "no"],
        ("watch", "condition"): ["excellent", "very good", "good", "poor", "very poor"],
    }
    return configured.get((asset, feature_key))


def infer_numeric_range(feature_key: str, text: str) -> tuple[float | None, float | None]:
    if feature_key == "grading_score":
        return 1, 10
    match = re.search(r"\b(\d+(?:\.\d+)?)\s*[-–—]\s*(\d+(?:\.\d+)?)\b", text)
    if match and "score" in feature_key:
        return float(match.group(1)), float(match.group(2))
    return None, None


def build_db_guide_asset_rules(workbook_path: Path, worksheet, header_map: dict[str, int]) -> dict[str, Any]:
    features = {}
    mappings = []

    for row_number, row in enumerate(worksheet.iter_rows(min_row=2, values_only=True), start=2):
        db_column = clean_text(first_value(row, header_map, ["db_column"]))
        if not db_column:
            continue
        db_table = clean_text(first_value(row, header_map, ["db_table"]))
        db_data_type = clean_text(first_value(row, header_map, ["db_column_data_type", "db_data_type", "data_type"]))
        json_key = clean_text(first_value(row, header_map, ["json_key"]))
        json_data_type = clean_text(first_value(row, header_map, ["json_key_data_type", "json_data_type"]))
        process_parsing = clean_text(first_value(row, header_map, ["process_parsing", "parsing", "validation", "validations"]))

        normalized_json_key = normalize_feature_name(json_key) if is_real_source_value(json_key) else None
        normalized_db_column = normalize_feature_name(db_column)
        feature_key = normalized_json_key or normalized_db_column
        rules = infer_rules(feature_key, json_data_type or db_data_type, process_parsing or "", process_parsing)
        if process_parsing and "not null" in process_parsing.lower():
            rules.append("required")

        mapping = {
            "source_feature_name": json_key if is_real_source_value(json_key) else db_column,
            "db_table": db_table,
            "db_column": db_column,
            "db_column_normalized": normalized_db_column,
            "db_data_type": db_data_type,
            "json_key": json_key if is_real_source_value(json_key) else None,
            "json_key_normalized": normalized_json_key,
            "json_data_type": json_data_type if is_real_source_value(json_data_type) else None,
            "data_type": json_data_type if is_real_source_value(json_data_type) else db_data_type,
            "definition": process_parsing,
            "sample": None,
            "restrictions": process_parsing,
            "rules": list(dict.fromkeys(rules)),
            "severity": infer_severity(feature_key, json_data_type or db_data_type, process_parsing or "", process_parsing),
            "source_row": row_number,
        }
        mappings.append(mapping)
        if feature_key not in features:
            features[feature_key] = mapping

    return {
        "asset_type": worksheet.title,
        "source_workbook": workbook_path.name,
        "source_sheet": worksheet.title,
        "features": features,
        "mappings": mappings,
        "feature_count": len(features),
        "mapping_count": len(mappings),
    }


def first_value(row: tuple[Any, ...], header_map: dict[str, int], headers: list[str]) -> Any:
    for header in headers:
        value = value_at(row, header_map, header)
        if value is not None:
            return value
    return None


def value_at(row: tuple[Any, ...], header_map: dict[str, int], header: str) -> Any:
    index = header_map.get(header)
    if index is None or index >= len(row):
        return None
    return row[index]


def infer_rules(feature_key: str, data_type: str, definition: str, restrictions: str | None) -> list[str]:
    type_text = (data_type or "").lower()
    rule_text = f"{feature_key} {definition or ''} {restrictions or ''}".lower()
    rules = ["source_fidelity"]
    if feature_key in {"id", "auction_lot_id", "auction_sale_id"}:
        rules.extend(["required", "uuid", "unique"])
    if "string" in type_text or "srting" in type_text:
        rules.extend(["trimmed", "no_placeholder"])
    if "url" in feature_key or "link" in feature_key:
        rules.append("url")
    if "currency" in feature_key or ("three-letter currency code" in rule_text and ("string" in type_text or "char" in type_text)):
        rules.append("currency_code")
    if "yyyy-mm-dd" in type_text or feature_key.endswith("_date") or feature_key == "sale_date":
        rules.append("date_yyyy_mm_dd")
    if any(token in type_text for token in ["integer", "float", "numeric"]):
        rules.append("numeric")
    if "integer" in type_text:
        rules.append("integer")
    if "float" in type_text:
        rules.append("float")
    if "bool" in type_text or "true/false" in rule_text or "1 or 0" in type_text:
        rules.append("boolean")
    if any(token in feature_key for token in ["price", "estimate", "mileage", "quantity", "count", "capacity", "hours"]):
        rules.append("non_negative")
    if "exclude the currency" in rule_text:
        rules.append("no_currency_symbol")
    if "classify" in rule_text or "one of the following" in rule_text:
        rules.append("controlled_value")
    if "1-10" in rule_text or "1 10" in rule_text:
        rules.extend(["range_1_to_10"])
    if "otherwise, 'n/a'" in rule_text or 'otherwise, "n/a"' in rule_text:
        rules.append("conditional_na_allowed")
    return list(dict.fromkeys(rules))


def infer_severity(feature_key: str, data_type: str, definition: str, restrictions: str | None) -> str:
    text = f"{feature_key} {data_type or ''} {definition or ''} {restrictions or ''}".lower()
    if feature_key == "id" or "unique identifier" in text:
        return "CRITICAL"
    if "url" in text or "currency" in text or "date" in text or "price" in text or "estimate" in text:
        return "ERROR"
    return "WARNING"


def normalize_header(value: Any) -> str:
    return normalize_key(str(value or ""))


def normalize_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_")


def normalize_feature_name(value: str) -> str:
    normalized = clean_text(value).strip().lower()
    normalized = normalized.replace("integer or null", "int")
    normalized = normalized.replace("printeger or null", "print")
    normalized = normalized.replace("mainteger or null", "maint")
    normalized = normalized.replace("color_integer or nullerior", "color_interior")
    normalized = normalized.replace("condition_integer or nullerior", "condition_interior")
    normalized = normalized.replace("short_printeger or null", "short_print")
    normalized = normalized.strip()
    return normalize_key(normalized)


def clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return text.replace("\u2018", "'").replace("\u2019", "'").replace("\u201c", '"').replace("\u201d", '"')


def serialize_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return clean_text(value)


def is_real_source_value(value: Any) -> bool:
    text = clean_text(value)
    return bool(text and text.strip().lower() not in {"n/a", "na", "none", "null", "-"})


if __name__ == "__main__":
    raise SystemExit(main())
