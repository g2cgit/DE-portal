"""JewelryV2 loading with nullable references for absent lookup groups."""
from __future__ import annotations

import uuid

from .listing_loader import _text, _number, _lookup, _one, _lock, load_listing


LOOKUPS = {
    "JewelryBrand": ("brand_identifier_id", ("brand_identifier",)),
    "JewelryModel": ("model_identifier_id", ("model_identifier",)),
    "JewelryCollection": ("collection_identifier_id", ("collection_identifier",)),
    "JewelryCountry": ("country_id", ("country_of_origin",)),
    "JewelryPrimary": ("primary_id", ("primary_metal_type", "primary_purity", "primary_color")),
    "JewelryGemstone": ("gemstone_id", ("gemstone_type", "gemstone_carat", "gemstone_shape", "gemstone_color", "gemstone_clarity")),
    "JewelryDiamond": ("diamond_id", ("diamond_carat", "diamond_color", "diamond_fancy_color", "diamond_clarity",
        "diamond_cut_type", "diamond_cut_grade", "diamond_brand", "diamond_certification", "diamond_certificate",
        "diamond_type", "diamond_potential", "diamond_source", "diamond_mounting", "diamond_polish", "diamond_symmetry", "diamond_fluorescence")),
    "JewelryPearl": ("pearl_id", ("pearl_type", "pearl_diameter", "pearl_color", "pearl_luster")),
    "JewelryEnamel": ("enamel_id", ("enamel_primary_color", "enamel_secondary_color")),
}
INTEGER_FIELDS = {"diamond_certificate", "diamond_potential", "gemstone_count", "diamond_count", "pearl_count", "diamond_mounted", "item_count"}
NUMBER_FIELDS = {"gemstone_carat", "diamond_carat", "pearl_diameter", "total_item_weight_measurement", "necklace_length_measurement",
                 "bracelet_length_measurement", "earring_length_measurement", "pendant_length_measurement", "chain_length_measurement", "diamond_size"}
FEATURE_FIELDS = ("product_name", "reference_identifier", "maker_signatures_and_hallmarks", "total_item_weight_measurement",
    "ring_size_measurement", "jewelry_category_and_subtypes", "necklace_length_measurement", "bracelet_length_measurement",
    "earring_length_measurement", "pendant_length_measurement", "chain_length_measurement", "gemstone_count", "diamond_count",
    "pearl_count", "gemstone_measurements", "diamond_mounted", "diamond_size", "design_style", "design_motif", "lab", "report_number", "inclusions_note", "item_count")


def normalize_jewelry_record(record):
    normalized = dict(record)
    variants = ("diamond_floresence", "diamond_flouresence", "diamond_fluorescence")
    supplied = [_text(record[key], key) for key in variants if record.get(key) is not None]
    supplied = [value for value in supplied if value is not None]
    if len(set(supplied)) > 1:
        raise ValueError("Conflicting diamond fluorescence spelling aliases")
    if supplied or any(key in record for key in variants):
        normalized["diamond_floresence"] = supplied[0] if supplied else None
    data_source = _text(record.get("data_source"), "data_source")
    if data_source is not None:
        normalized["data_source"] = "Auction" if data_source.casefold() == "auction" else data_source
    return normalized


def prepare_jewelry(record):
    """Validate source-only fields before executing any SQL."""
    record = normalize_jewelry_record(record)
    if _text(record.get("asset_type"), "asset_type", True).casefold() != "jewelry":
        raise ValueError("Jewelry loader requires asset_type Jewelry")
    uuid.UUID(_text(record.get("ID"), "ID", True))
    values = {}
    all_fields = set(FEATURE_FIELDS) | {field for _, fields in LOOKUPS.values() for field in fields}
    for field in all_fields:
        value = record.get("diamond_floresence") if field == "diamond_fluorescence" else record.get(field)
        if field in INTEGER_FIELDS:
            values[field] = _number(value, field, integer=True)
        elif field in NUMBER_FIELDS:
            values[field] = _number(value, field)
        else:
            values[field] = _text(value, field)
    return record, values


def lookup_is_empty(record, table):
    """Missing source attributes do not imply that the item lacks that feature."""
    record = normalize_jewelry_record(record)
    fields = LOOKUPS[table][1]
    values = [record.get("diamond_floresence" if field == "diamond_fluorescence" else field) for field in fields]
    return all(value is None or (isinstance(value, str) and not value.strip()) for value in values)


def load_jewelry(cur, record):
    record, values = prepare_jewelry(record)
    json_id = str(uuid.UUID(record["ID"].strip()))
    _lock(cur, "Jewelry:" + json_id)
    existing = _one(cur, 'SELECT asset_listing_id FROM public."AssetProcessing" WHERE json_id=%s', (json_id,))
    legacy = None
    cur.execute("SELECT 1 FROM information_schema.columns WHERE table_schema='public' AND table_name='JewelryFeatures' AND column_name='auction_lot_id'")
    if cur.fetchone():
        legacy = _one(cur, 'SELECT jf.jewelry_id FROM public."JewelryFeatures" jf JOIN public."LotProcessing" lp ON jf.auction_lot_id=lp.auction_lot_id WHERE lp.json_id=%s', (json_id,))
    listing_id = load_listing(cur, record, "Jewelry", existing)
    references = {
        pk: None if all(values[field] is None for field in fields)
        else _lookup(cur, table, pk, {field: values[field] for field in fields})
        for table, (pk, fields) in LOOKUPS.items()
    }
    feature = _one(cur, 'SELECT jewelry_id FROM public."JewelryFeatures" WHERE asset_listing_id=%s', (listing_id,))
    feature_id = feature[0] if feature else legacy[0] if legacy else None
    data = {"asset_listing_id": listing_id, **references, **{field: values[field] for field in FEATURE_FIELDS}}
    if feature_id is not None:
        data = {"jewelry_id": feature_id, **data}
    columns = ", ".join(f'"{field}"' for field in data)
    placeholders = ", ".join("%s" for _ in data)
    update = ", ".join(f'"{field}"=EXCLUDED."{field}"' for field in data if field != "jewelry_id")
    cur.execute(f'INSERT INTO public."JewelryFeatures" ({columns}) VALUES ({placeholders}) ON CONFLICT (jewelry_id) DO UPDATE SET {update} RETURNING jewelry_id', tuple(data.values()))
    return cur.fetchone()[0]
