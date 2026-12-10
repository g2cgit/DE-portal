"""WatchV2 loading through the generalized listing and price tables."""
from __future__ import annotations

import uuid

from .listing_loader import _text, _number, _one, _lock, _lookup, load_listing


LOOKUPS = {
    "WatchBrandModel": ("brand_model_id", ("brand", "model")),
    "WatchCaseMaterial": ("case_material_id", ("case_material",)),
    "WatchBandMaterial": ("band_material_id", ("band_material",)),
    "WatchDialColor": ("dial_color_id", ("dial_color",)),
    "WatchGoldType": ("gold_type_id", ("gold_type",)),
}
BOOLEAN_FIELDS = ("box", "papers", "gold_present", "diamonds")
CONDITIONS = ("excellent", "very good", "good", "poor", "very poor")
OPTIONAL_SOURCE_FIELDS = {field for _, fields in LOOKUPS.values() for field in fields} | set(BOOLEAN_FIELDS) | {
    "year_manufactured", "diamonds_quantity", "karats", "ref_no", "case_size", "condition",
}


def normalize_watch_record(record):
    normalized = dict(record)
    for field in OPTIONAL_SOURCE_FIELDS:
        value = record.get(field)
        if isinstance(value, str) and value.strip().casefold() in {"", "nan", "none", "null"}:
            normalized[field] = None
    data_source = _text(record.get("data_source"), "data_source")
    if data_source is not None:
        normalized["data_source"] = "Auction" if data_source.casefold() == "auction" else data_source
    return normalized


def _watch_text(value, field, required=False):
    _text(value, field, required)
    result = value
    if result is not None and len(result) > 255:
        raise ValueError(f"{field} must be at most 255 characters")
    return result


def prepare_watch(record):
    """Validate supplied fields; absent Watch attributes remain NULL."""
    record = normalize_watch_record(record)
    uuid.UUID(_text(record.get("ID"), "ID", True))
    if _text(record.get("asset_type"), "asset_type", True).casefold() != "watch":
        raise ValueError("Watch loader requires asset_type Watch")
    _watch_text(record.get("source_name"), "source_name", True)
    _watch_text(record.get("sale_id"), "sale_id", True)
    _watch_text(record.get("data_source"), "data_source", True)
    values = {}
    for _, fields in LOOKUPS.values():
        for field in fields:
            value = _watch_text(record.get(field), field)
            values[field] = None if isinstance(value, str) and not value.strip() else value
    # Preserve literal box/papers key mapping despite the reversed SOT prose.
    for field in BOOLEAN_FIELDS:
        value = record.get(field)
        if value is not None and (type(value) is not int or value not in (0, 1)):
            raise ValueError(f"{field} must be the integer 0 or 1, or NULL")
        values[field] = None if value is None else bool(value)
    for field in ("year_manufactured", "diamonds_quantity"):
        values[field] = _number(record.get(field), field, integer=True)
        if values[field] is not None and not -(2**31) <= values[field] < 2**31:
            raise ValueError(f"{field} is outside the PostgreSQL integer range")
    values["karats"] = _number(record.get("karats"), "karats")
    values["reference_number"] = _watch_text(record.get("ref_no"), "ref_no")
    values["case_size"] = _watch_text(record.get("case_size"), "case_size")
    values["condition"] = _watch_text(record.get("condition"), "condition")
    if values["condition"] is not None and values["condition"] not in CONDITIONS:
        raise ValueError("condition must be one of: " + ", ".join(CONDITIONS))
    return record, values


def lookup_is_empty(record, table):
    record = normalize_watch_record(record)
    return all(record.get(field) is None or (isinstance(record.get(field), str) and not record[field].strip())
               for field in LOOKUPS[table][1])


def load_watch(cur, record):
    record, values = prepare_watch(record)
    json_id = str(uuid.UUID(record["ID"].strip()))
    _lock(cur, "Watch:" + json_id)
    existing = _one(cur, 'SELECT asset_listing_id FROM public."AssetProcessing" WHERE json_id=%s', (json_id,))
    legacy = None
    cur.execute("SELECT 1 FROM information_schema.columns WHERE table_schema='public' AND table_name='WatchFeatures' AND column_name='auction_lot_id'")
    if cur.fetchone():
        legacy = _one(cur, 'SELECT wf.watch_id FROM public."WatchFeatures" wf JOIN public."LotProcessing" lp ON wf.auction_lot_id=lp.auction_lot_id WHERE lp.json_id=%s', (json_id,))
    listing_id = load_listing(cur, record, "Watch", existing, preserve_text=True)
    references = {pk: None if all(values[field] is None for field in fields)
                  else _lookup(cur, table, pk, {field: values[field] for field in fields})
                  for table, (pk, fields) in LOOKUPS.items()}
    feature = _one(cur, 'SELECT watch_id FROM public."WatchFeatures" WHERE asset_listing_id=%s', (listing_id,))
    watch_id = feature[0] if feature else legacy[0] if legacy else str(uuid.uuid4())
    feature_values = {field: value for field, value in values.items()
                      if field not in {field for _, fields in LOOKUPS.values() for field in fields}}
    data = {"watch_id": watch_id, "asset_listing_id": listing_id, **references, **feature_values}
    columns = ", ".join(f'"{field}"' for field in data)
    placeholders = ", ".join("%s" for _ in data)
    updates = ", ".join(f'"{field}"=EXCLUDED."{field}"' for field in data if field != "watch_id")
    cur.execute(f'INSERT INTO public."WatchFeatures" ({columns}) VALUES ({placeholders}) ON CONFLICT (watch_id) DO UPDATE SET {updates}', tuple(data.values()))
    return watch_id
