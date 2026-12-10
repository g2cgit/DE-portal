from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .schema_manifest import SUPPORTED_ASSET_TYPES, canonical_asset_type, normalize_asset_type


class InputValidationError(ValueError):
    pass


@dataclass(frozen=True)
class InputBatch:
    path: Path
    records: tuple[dict[str, Any], ...]
    asset_type_counts: dict[str, int]
    source_available: bool = True
    source_name: str = "LOCAL_INPUT"
    source_record_indices: tuple[int, ...] = ()


def discover_input_files(input_dir: Path) -> list[Path]:
    if not input_dir.exists():
        return []
    return sorted(path for path in input_dir.glob("*.json") if path.is_file() and not path.name.startswith("."))


def load_and_validate_input_file(
    path: Path,
    *,
    allowed_asset_types: set[str] | None = None,
    default_asset_type: str | None = None,
) -> InputBatch:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise InputValidationError(f"{path.name}: malformed JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}") from exc

    if isinstance(raw, dict) and isinstance(raw.get("data"), list):
        raw_records = raw["data"]
    elif isinstance(raw, dict) and isinstance(raw.get("records"), list):
        raw_records = raw["records"]
    elif isinstance(raw, list):
        raw_records = raw
    elif isinstance(raw, dict):
        raw_records = [raw]
    else:
        raise InputValidationError(f"{path.name}: top-level JSON must be a record, an array, or an object with a data/records array.")

    if not all(isinstance(record, dict) for record in raw_records):
        raise InputValidationError(f"{path.name}: every record must be a JSON object.")

    allowed_asset_types = (
        {normalize_asset_type(value) for value in allowed_asset_types}
        if allowed_asset_types is not None
        else None
    )
    seen_ids: set[str] = set()
    duplicates: set[str] = set()
    asset_type_counts: Counter[str] = Counter()
    normalized_records = []
    source_record_indices = []
    for index, record in enumerate(raw_records, start=1):
        raw_asset_type = record.get("asset_type")
        normalized_asset_type = normalize_asset_type(raw_asset_type)
        if normalized_asset_type is None and default_asset_type:
            raw_asset_type = default_asset_type
            normalized_asset_type = normalize_asset_type(raw_asset_type)
        if normalized_asset_type is None:
            raise InputValidationError(f"{path.name}: record {index} is missing required asset_type.")
        if normalized_asset_type not in SUPPORTED_ASSET_TYPES:
            if allowed_asset_types is not None:
                continue
            raise InputValidationError(f"{path.name}: record {index} has unsupported asset_type {raw_asset_type!r}.")
        if allowed_asset_types is not None and normalized_asset_type not in allowed_asset_types:
            continue

        json_id = _first_present(record, "ID", "id")
        if json_id is None or str(json_id).strip() == "":
            raise InputValidationError(f"{path.name}: record {index} is missing required ID.")
        json_id_text = str(json_id).strip()
        if json_id_text in seen_ids:
            duplicates.add(json_id_text)
        seen_ids.add(json_id_text)

        canonical = canonical_asset_type(raw_asset_type)
        copied = dict(record)
        copied["ID"] = json_id_text
        copied["asset_type"] = canonical
        if canonical == "Artwork":
            from .artwork_normalization import normalize_artwork_record
            copied = normalize_artwork_record(copied)
        elif canonical == "Car":
            from .car_loader import normalize_car_record
            copied = normalize_car_record(copied)
        elif canonical == "Jet":
            copied = _normalize_jet_fields(copied)
        elif canonical == "Jewelry":
            copied = _normalize_jewelry_fields(copied)
        elif canonical == "Watch":
            from .watch_loader import normalize_watch_record
            copied = normalize_watch_record(copied)
        normalized_records.append(copied)
        source_record_indices.append(index)
        asset_type_counts[canonical] += 1

    if duplicates:
        duplicate_list = ", ".join(sorted(duplicates))
        raise InputValidationError(f"{path.name}: duplicate JSON ID value(s): {duplicate_list}.")

    return InputBatch(path=path, records=tuple(normalized_records), asset_type_counts=dict(asset_type_counts),
                      source_record_indices=tuple(source_record_indices))


def _first_present(record: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in record:
            return record[key]
    return None


def _normalize_jet_fields(record: dict[str, Any]) -> dict[str, Any]:
    """Map known Aircraft Post names to the canonical Jet SOT field names."""
    normalized = dict(record)
    aliases = {
        "type": "jet_type",
        "manufacture_year": "manufacturer_year",
        "specifications_and_parts": "specifications_parts",
        "engine_maintenance_and_programs": "engine_maintenance_programs",
        "certifications_and_inspections": "certifications_inspections",
    }
    for canonical, source in aliases.items():
        if canonical not in normalized and source in normalized:
            normalized[canonical] = normalized.get(source)

    if "engine_model_and_manufacturer" not in normalized:
        parts = [
            str(normalized[key]).strip()
            for key in ("engine_model", "engine_manufacturer")
            if normalized.get(key) is not None and str(normalized.get(key)).strip()
        ]
        normalized["engine_model_and_manufacturer"] = " / ".join(parts) if parts else None
    return normalized


def _normalize_jewelry_fields(record: dict[str, Any]) -> dict[str, Any]:
    """Flatten the current Jewelry SOT composite fields for database mappings."""
    normalized = dict(record)

    def set_value(key: str, value: Any) -> None:
        if value is not None and (key not in normalized or normalized.get(key) is None):
            normalized[key] = value

    def mapping(value: Any) -> dict[str, Any]:
        parsed = _structured_json_value(value)
        return parsed if isinstance(parsed, dict) else {}

    brand_model = mapping(record.get("brand_and_model_identifiers"))
    if brand_model:
        for source, target in {
            "brand": "brand_identifier",
            "collection": "collection_identifier",
            "model": "model_identifier",
            "reference": "reference_identifier",
        }.items():
            set_value(target, brand_model.get(source))
    else:
        set_value("brand_identifier", record.get("brand_and_model_identifiers"))

    primary = mapping(record.get("primary_metal_specification"))
    if primary:
        for source, target in {
            "metal_type": "primary_metal_type",
            "purity": "primary_purity",
            "color": "primary_color",
        }.items():
            set_value(target, primary.get(source))
    else:
        set_value("primary_metal_type", record.get("primary_metal_specification"))

    gemstone = mapping(record.get("primary_gemstone_specification"))
    if gemstone:
        for source, target in {
            "type": "gemstone_type",
            "carat": "gemstone_carat",
            "shape": "gemstone_shape",
            "color": "gemstone_color",
            "clarity": "gemstone_clarity",
            "measurements_mm": "gemstone_measurements",
        }.items():
            set_value(target, gemstone.get(source))
    else:
        set_value("gemstone_type", record.get("primary_gemstone_specification"))

    diamond = mapping(record.get("diamond_set_specification"))
    if diamond:
        for source, target in {
            "carat": "diamond_carat",
            "color": "diamond_color",
            "fancy_color": "diamond_fancy_color",
            "clarity": "diamond_clarity",
            "cut_type": "diamond_cut_type",
            "cut_grade": "diamond_cut_grade",
            "brand": "diamond_brand",
            "certification": "diamond_certification",
            "certificate": "diamond_certificate",
            "type": "diamond_type",
            "potential": "diamond_potential",
            "source": "diamond_source",
            "mounted": "diamond_mounted",
            "mounting": "diamond_mounting",
            "size": "diamond_size",
            "polish": "diamond_polish",
            "symmetry": "diamond_symmetry",
            "fluorescence": "diamond_flouresence",
        }.items():
            set_value(target, diamond.get(source))
    else:
        set_value("diamond_type", record.get("diamond_set_specification"))

    pearl = mapping(record.get("pearl_specification"))
    if pearl:
        for source, target in {
            "type": "pearl_type",
            "diameter_mm": "pearl_diameter",
            "count": "pearl_count",
            "color": "pearl_color",
            "luster": "pearl_luster",
        }.items():
            set_value(target, pearl.get(source))
    else:
        set_value("pearl_type", record.get("pearl_specification"))

    design = _structured_json_value(record.get("design_style_and_motif"))
    if isinstance(design, dict):
        set_value("design_style", design.get("style"))
        set_value("design_motif", design.get("motif"))
    elif isinstance(design, list):
        set_value("design_style", design[0] if design else None)
        set_value("design_motif", design[1] if len(design) > 1 else None)
    else:
        set_value("design_style", design)

    enamel = _structured_json_value(record.get("enamel_color"))
    if isinstance(enamel, dict):
        set_value("enamel_primary_color", enamel.get("primary") or enamel.get("primary_color"))
        set_value("enamel_secondary_color", enamel.get("secondary") or enamel.get("secondary_color"))
    elif isinstance(enamel, list):
        set_value("enamel_primary_color", enamel[0] if enamel else None)
        set_value("enamel_secondary_color", enamel[1] if len(enamel) > 1 else None)
    else:
        set_value("enamel_primary_color", enamel)

    certification = mapping(record.get("inclusions_and_certification"))
    if certification:
        for source, target in {
            "lab": "lab",
            "report_number": "report_number",
            "inclusions_note": "inclusions_note",
        }.items():
            set_value(target, certification.get(source))
    else:
        set_value("inclusions_note", record.get("inclusions_and_certification"))

    from .jewelry_loader import normalize_jewelry_record
    try:
        return normalize_jewelry_record(normalized)
    except ValueError as exc:
        raise InputValidationError(str(exc)) from exc


def _structured_json_value(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text or text[0] not in "[{":
        return value
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return value
