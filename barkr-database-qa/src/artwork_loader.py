"""ArtworkV2 loader; each caller commits or rolls back one complete record."""
from __future__ import annotations

import json
import re
import uuid
from datetime import date, datetime
from decimal import Decimal, InvalidOperation


from .listing_loader import _text, _number, _date, _boolean, _one, _lock, _lookup, load_listing
from .artwork_normalization import prepare_artwork_dimensions


def load_artwork(cur, record):
    """Load by JSON ID; preserve listing/feature/price IDs when reloading."""
    record, dimensions, unit = prepare_artwork_dimensions(record)
    json_id = str(uuid.UUID(_text(record.get("ID"), "ID", required=True)))
    if _text(record.get("asset_type"), "asset_type", required=True).lower() != "artwork":
        raise ValueError("Artwork loader requires asset_type Artwork")
    if "ceation_year_end" in record:
        raise ValueError("Correct ceation_year_end to creation_year_end upstream")
    _lock(cur, "Artwork:" + json_id)
    existing = _one(cur, 'SELECT asset_listing_id FROM public."AssetProcessing" WHERE json_id = %s', (json_id,))
    legacy = None
    # The compatibility migration keeps legacy columns/rows. Reuse the original
    # feature row when this JSON ID was loaded through the old auction path.
    cur.execute("SELECT 1 FROM information_schema.columns WHERE table_schema='public' AND table_name='ArtworkFeatures' AND column_name='auction_lot_id'")
    if cur.fetchone():
        legacy = _one(cur, 'SELECT af.artwork_id FROM public."ArtworkFeatures" af JOIN public."LotProcessing" lp ON af.auction_lot_id = lp.auction_lot_id WHERE lp.json_id = %s', (json_id,))

    listing_id = load_listing(cur, record, "Artwork", existing)

    artist_id = _lookup(cur, "Artist", "artist_id", {
        "artist_name": _text(record.get("artist_name"), "artist_name", True),
        "artist_birth": _number(record.get("artist_birth"), "artist_birth", True),
        "artist_death": _number(record.get("artist_death"), "artist_death", True)}, uuid_pk=True)
    medium_id = _lookup(cur, "ArtworkMedium", "medium_id", {"medium": _text(record.get("medium"), "medium", True)})
    material_id = _lookup(cur, "ArtworkMaterial", "material_id", {"material": _text(record.get("material"), "material", True), "medium_id": medium_id})
    authorship_id = _lookup(cur, "Authorship", "authorship_id", {"authorship": _text(record.get("authorship"), "authorship", True)})
    unit_id = _lookup(cur, "ArtworkUnit", "unit_id", {"unit": unit}) if unit is not None else None
    feature = _one(cur, 'SELECT artwork_id FROM public."ArtworkFeatures" WHERE asset_listing_id=%s', (listing_id,))
    artwork_id = feature[0] if feature else legacy[0] if legacy else str(uuid.uuid4())
    values = {
        "artwork_id": artwork_id, "asset_listing_id": listing_id,
        "artwork_title": _text(record.get("artwork_title"), "artwork_title"),
        "artist_id": artist_id, "authorship_id": authorship_id, "material_id": material_id,
        "depth": dimensions["length"], "width": dimensions["width"],
        "height": dimensions["height"], "unit_id": unit_id,
        **{key: _boolean(record.get(key), key) for key in ("signed", "dated", "titled")},
        **{key: _number(record.get(key), key, True) for key in ("creation_year_start", "creation_year_end")},
        **{key: _text(record.get(key), key) for key in ("provenance", "subject_matter", "edition")},
        "item_count": _number(record.get("item_count"), "item_count", True),
    }
    columns = ", ".join(f'"{key}"' for key in values)
    updates = ", ".join(f'"{key}"=EXCLUDED."{key}"' for key in values if key != "artwork_id")
    placeholders = ", ".join("%s" for _ in values)
    cur.execute(f'INSERT INTO public."ArtworkFeatures" ({columns}) VALUES ({placeholders}) ON CONFLICT (artwork_id) DO UPDATE SET {updates}', tuple(values.values()))


