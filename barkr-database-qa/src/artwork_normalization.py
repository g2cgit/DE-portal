"""Normalize missing dimension units without guessing a measurement scale."""
from .listing_loader import _number, _text


DIMENSION_FIELDS = ("length", "width", "height")
MISSING_UNIT_MARKERS = {"", "n/a", "na", "none", "null", "nan"}


def normalize_artwork_record(record):
    normalized = dict(record)
    unit = record.get("unit")
    if (all(record.get(field) is None for field in DIMENSION_FIELDS)
            and isinstance(unit, str) and unit.strip().casefold() in MISSING_UNIT_MARKERS):
        normalized["unit"] = None
    return normalized


def unit_is_missing_without_dimensions(record):
    record = normalize_artwork_record(record)
    return record.get("unit") is None and all(record.get(field) is None for field in DIMENSION_FIELDS)


def prepare_artwork_dimensions(record):
    record = normalize_artwork_record(record)
    dimensions = {field: _number(record.get(field), field) for field in DIMENSION_FIELDS}
    unit = _text(record.get("unit"), "unit")
    if unit is None and any(value is not None for value in dimensions.values()):
        raise ValueError("unit is required when any Artwork dimension is supplied; use mm, cm, or in")
    if unit is not None and unit not in {"mm", "cm", "in"}:
        raise ValueError("unit must be mm, cm, or in; missing units are allowed only without dimensions")
    return record, dimensions, unit
