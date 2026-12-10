import copy
import logging
import uuid
from pathlib import Path

from test_artwork_loader_postgres import conn, initialize, rows
from test_car_loader import car_record
from src.car_loader import LOOKUPS
from src.db_verifier import verify_batches
from src.input_validator import InputBatch
from src.local_loader import load_batches


def batch(record):
    return InputBatch(Path("car-test.json"), (record,), {"Car": 1})


def load(conn, record):
    return load_batches(conn, [batch(record)], logging.getLogger(__name__))


def test_fresh_car_load_repeat_and_post_push_qa(conn, car_record):
    initialize(conn)
    assert load(conn, car_record).inserted_records == 1
    ids = rows(conn, 'SELECT car_id,asset_listing_id FROM "CarFeatures"')
    prices = rows(conn, 'SELECT asset_price_id FROM "AssetPrice" ORDER BY asset_price_id')
    assert len(prices) == 2
    assert rows(conn, 'SELECT asset_price_id FROM "AssetListing"') == [(None,)]
    assert rows(conn, 'SELECT data_source FROM "DataSource"') == [("Auction",)]
    assert rows(conn, 'SELECT manufacturer,model FROM "CarManufacturer"') == [("Ferrari", "911 Carrera RS")]
    assert rows(conn, 'SELECT year_of_manufacture,engine_number,mileage,spare_wheel FROM "CarFeatures"') == [(1973, " Engine-001 ", "45,000 km", False)]
    assert rows(conn, 'SELECT sale_url FROM "SaleEvent"') == [(car_record["sale_url"],)]
    assert not rows(conn, 'SELECT * FROM "LotProcessing"')
    assert load(conn, car_record).reused_records == 1
    assert rows(conn, 'SELECT car_id,asset_listing_id FROM "CarFeatures"') == ids
    assert rows(conn, 'SELECT asset_price_id FROM "AssetPrice" ORDER BY asset_price_id') == prices
    result = verify_batches(conn, [batch(car_record)])
    assert result.records_found == 1
    assert not [(r.get("field"), r["status"], r["message"]) for r in result.rows if r["status"] != "PASS"]
    assert set(LOOKUPS).issubset({r.get("referenced_table") for r in result.rows})


def test_car_lookup_uniqueness_uses_full_tuples_and_detects_wrong_fk(conn, car_record):
    initialize(conn)
    assert load(conn, car_record).inserted_records == 1
    other = copy.deepcopy(car_record)
    other.update(ID=str(uuid.uuid4()), model="Another model")
    assert load(conn, other).inserted_records == 1
    assert len(rows(conn, 'SELECT * FROM "CarManufacturer"')) == 2
    assert not [r for r in verify_batches(conn, [batch(other)]).rows if r["status"] != "PASS"]
    with conn:
        with conn.cursor() as cur:
            cur.execute('UPDATE "CarFeatures" SET manufacturer_id=(SELECT min(manufacturer_id) FROM "CarManufacturer")')
    result = verify_batches(conn, [batch(other)])
    assert any(r.get("field") == "model" and r["status"] == "FAIL" for r in result.rows)


def test_invalid_car_rolls_back_all_listing_and_lookup_writes(conn, car_record):
    initialize(conn)
    invalid = copy.deepcopy(car_record)
    invalid["asset_price"][1]["currency"] = "INVALID"
    assert load(conn, invalid).failed_records == 1
    for table in ("AssetProcessing", "AssetListing", "SaleEvent", "CarFeatures", "CarManufacturer"):
        assert not rows(conn, f'SELECT * FROM "{table}"')
    invalid = copy.deepcopy(car_record)
    invalid.update(body_style=None, plate_type=None)
    assert load(conn, invalid).failed_records == 1
    assert not rows(conn, 'SELECT * FROM "CarBody"')


def test_readback_detects_strict_boolean_errors_and_missing_required_lookup(conn, car_record):
    initialize(conn)
    assert load(conn, car_record).inserted_records == 1
    bad = copy.deepcopy(car_record)
    bad["spare_wheel"] = "false"
    assert any(r.get("field") == "spare_wheel" and r["status"] == "TYPE_ERROR" for r in verify_batches(conn, [batch(bad)]).rows)
    with conn:
        with conn.cursor() as cur:
            cur.execute('ALTER TABLE "CarFeatures" ALTER COLUMN car_body_id DROP NOT NULL')
            cur.execute('UPDATE "CarFeatures" SET car_body_id=NULL')
    assert any(r.get("field") == "body_style" and r["status"] == "FAIL" for r in verify_batches(conn, [batch(car_record)]).rows)


def test_legacy_car_migration_preserves_links_and_reuses_feature_identity(conn, car_record):
    initialize(conn)
    assert load(conn, car_record).inserted_records == 1
    car_id, listing_id = rows(conn, 'SELECT car_id,asset_listing_id FROM "CarFeatures"')[0]
    legacy_sale = str(uuid.uuid4())
    with conn:
        with conn.cursor() as cur:
            cur.execute('INSERT INTO "AuctionHouse" (auction_house_id,auction_house) VALUES (1,\'Legacy test house\')')
            cur.execute('''INSERT INTO "AuctionSale" (auction_sale_id,json_sale_id,auction_house_id,currency_id,asset_type_id,location_id)
                SELECT %s,'legacy-car-sale',1,(SELECT min(currency_id) FROM "Currency"),
                (SELECT min(asset_type_id) FROM "AssetType"),(SELECT min(location_id) FROM "Location")''', (legacy_sale,))
            cur.execute('INSERT INTO "AuctionLot" (auction_lot_id,auction_sale_id) VALUES (%s,%s)', (listing_id, legacy_sale))
            cur.execute('INSERT INTO "LotProcessing" (lot_process_id,auction_lot_id,json_id,push_date) VALUES (1,%s,%s,CURRENT_TIMESTAMP)', (listing_id, car_record["ID"]))
            cur.execute('ALTER TABLE "CarFeatures" DROP CONSTRAINT "CarFeatures_asset_listing_id_fkey"')
            cur.execute('ALTER TABLE "CarFeatures" DROP COLUMN auction_lot_id')
            cur.execute('ALTER TABLE "CarFeatures" RENAME COLUMN asset_listing_id TO auction_lot_id')
            cur.execute('ALTER TABLE "CarFeatures" ADD CONSTRAINT legacy_car_lot_fk FOREIGN KEY (auction_lot_id) REFERENCES "AuctionLot"(auction_lot_id)')
            cur.execute('DELETE FROM "AssetProcessing"')
    assert initialize(conn).initialized
    assert rows(conn, 'SELECT car_id,auction_lot_id,asset_listing_id FROM "CarFeatures"') == [(car_id, listing_id, None)]
    assert not initialize(conn).initialized
    assert load(conn, car_record).inserted_records == 1
    result = rows(conn, 'SELECT car_id,auction_lot_id,asset_listing_id FROM "CarFeatures"')
    assert result[0][0:2] == (car_id, listing_id) and result[0][2] is not None
    assert len(result) == 1
    assert rows(conn, "SELECT count(*) FROM pg_constraint WHERE conrelid='public.\"CarFeatures\"'::regclass AND conname='legacy_car_lot_fk'") == [(1,)]
    assert not [r for r in verify_batches(conn, [batch(car_record)]).rows if r["status"] != "PASS"]
