"""CarV2 loading rules from carprocess.xlsx; caller owns the record transaction."""
from __future__ import annotations

import re
import uuid

from .listing_loader import _text, _one, _lock, _lookup, load_listing


LOOKUPS = {
    "CarManufacturer": ("manufacturer_id", ("manufacturer", "model")),
    "CarCoachBuilder": ("coach_builder_id", ("coach_builder",)),
    "CarEngine": ("engine_type_id", ("engine_type",)),
    "CarTransmission": ("transmission_type_id", ("transmission_type",)),
    "CarBody": ("car_body_id", ("body_style", "plate_type")),
    "CarColor": ("color_id", ("color_exterior", "color_interior")),
    "CarCondition": ("condition_id", ("condition_exterior", "condition_interior", "condition_mechanical")),
    "CarWheel": ("wheel_tire_id", ("wheel_type", "wheel_material")),
    "CarTire": ("car_tire_id", ("tire_brand", "tire_type")),
}
REQUIRED_LOOKUP_FIELDS = {"manufacturer", "model", "coach_builder", "engine_type", "transmission_type",
                          "color_exterior", "color_interior", "wheel_type", "wheel_material"}
REQUIRED_TEXT_FIELDS = ("mileage", "restoration_history", "maintenance_records", "provenance", "production_number",
    "notable_awards", "race_history", "factory_options", "tools_and_accessories", "documentation", "current_status",
    "historical_significance", "cultural_reference")
OPTIONAL_TEXT_FIELDS = ("chassis_number", "engine_number", "body_number", "engine_displacement", "drivetrain",
                       "suspension", "brake", "wheel_size", "tire_size")
BOOLEAN_FIELDS = ("matching_numbers", "spare_wheel")
FEATURE_FIELDS = ("year_of_manufacture", *REQUIRED_TEXT_FIELDS, *OPTIONAL_TEXT_FIELDS, *BOOLEAN_FIELDS)


def normalize_car_record(record):
    normalized = dict(record)
    value = _text(record.get("data_source"), "data_source")
    if value is not None:
        normalized["data_source"] = "Auction" if value.casefold() == "auction" else value
    return normalized


def _car_text(value, field, required=False):
    _text(value, field, required)
    if value is not None and field not in {"coach_builder", "body_style",
            "plate_type", "condition_mechanical", "tire_brand", "tire_type", "engine_number", "provenance"} and len(value) > 255:
        raise ValueError(f"{field} must be at most 255 characters")
    return value


def prepare_car(record):
    record = normalize_car_record(record)
    uuid.UUID(_text(record.get("ID"), "ID", True))
    if _text(record.get("asset_type"), "asset_type", True).casefold() != "car":
        raise ValueError("Car loader requires asset_type Car")
    for field in ("source_name", "sale_id", "data_source"):
        _car_text(record.get(field), field, True)
    values = {}
    for table, (_pk, fields) in LOOKUPS.items():
        for field in fields:
            value = _car_text(record.get(field), field, field in REQUIRED_LOOKUP_FIELDS)
            values[field] = None if isinstance(value, str) and not value.strip() else value
        if all(values[field] is None for field in fields):
            raise ValueError(f"{table} requires at least one source attribute to resolve its required foreign key; no placeholder is allowed")
    for field in (*REQUIRED_TEXT_FIELDS, *OPTIONAL_TEXT_FIELDS):
        values[field] = _car_text(record.get(field), field, field in REQUIRED_TEXT_FIELDS)
    for field in BOOLEAN_FIELDS:
        value = record.get(field)
        if type(value) is not bool:
            raise ValueError(f"{field} must be a JSON boolean (true/false)")
        values[field] = value
    year = _text(record.get("year_of_manufacture"), "year_of_manufacture")
    if year is not None and not re.fullmatch(r"[+-]?\d+", year):
        raise ValueError("year_of_manufacture must be an integer year string or NULL")
    values["year_of_manufacture"] = int(year) if year is not None else None
    if values["year_of_manufacture"] is not None and not -(2**63) <= values["year_of_manufacture"] < 2**63:
        raise ValueError("year_of_manufacture is outside the PostgreSQL bigint range")
    return record, values


def load_car(cur, record):
    record, values = prepare_car(record)
    json_id = str(uuid.UUID(record["ID"].strip()))
    _lock(cur, "Car:" + json_id)
    existing = _one(cur, 'SELECT asset_listing_id FROM public."AssetProcessing" WHERE json_id=%s', (json_id,))
    legacy = None
    cur.execute("SELECT 1 FROM information_schema.columns WHERE table_schema='public' AND table_name='CarFeatures' AND column_name='auction_lot_id'")
    if cur.fetchone():
        legacy = _one(cur, 'SELECT cf.car_id FROM public."CarFeatures" cf JOIN public."LotProcessing" lp ON cf.auction_lot_id=lp.auction_lot_id WHERE lp.json_id=%s', (json_id,))
    listing_id = load_listing(cur, record, "Car", existing, preserve_text=True)
    references = {pk: _lookup(cur, table, pk, {field: values[field] for field in fields})
                  for table, (pk, fields) in LOOKUPS.items()}
    feature = _one(cur, 'SELECT car_id FROM public."CarFeatures" WHERE asset_listing_id=%s', (listing_id,))
    feature_id = feature[0] if feature else legacy[0] if legacy else None
    data = {"asset_listing_id": listing_id, **references, **{field: values[field] for field in FEATURE_FIELDS}}
    if feature_id is not None:
        data = {"car_id": feature_id, **data}
    columns = ", ".join(f'"{field}"' for field in data)
    placeholders = ", ".join("%s" for _ in data)
    update = ", ".join(f'"{field}"=EXCLUDED."{field}"' for field in data if field != "car_id")
    cur.execute(f'INSERT INTO public."CarFeatures" ({columns}) VALUES ({placeholders}) ON CONFLICT (car_id) DO UPDATE SET {update} RETURNING car_id', tuple(data.values()))
    return cur.fetchone()[0]
