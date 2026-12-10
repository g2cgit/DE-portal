"""Opt-in integration tests against a disposable database on localhost only.

Run with ARTWORK_TEST_PORT pointing at a temporary local PostgreSQL server.
No project .env or cloud connection configuration is read.
"""
import copy
import logging
import os
import uuid
from pathlib import Path

import pytest

from src import local_loader
from src.db_verifier import verify_batches
from src.input_validator import InputBatch
from src.schema_initializer import ensure_barkr_schema
from src.schema_manifest import ALL_BARKR_TABLES


PROJECT_ROOT = Path(__file__).resolve().parents[1]
LOGGER = logging.getLogger(__name__)


@pytest.fixture
def conn():
    port = os.getenv("ARTWORK_TEST_PORT")
    if not port:
        pytest.skip("Set ARTWORK_TEST_PORT to a temporary local PostgreSQL server")
    import psycopg2
    from psycopg2 import sql
    name = "artwork_test_" + uuid.uuid4().hex
    config = dict(host="127.0.0.1", port=int(port), user="postgres")
    admin = psycopg2.connect(dbname="postgres", **config)
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    connection = psycopg2.connect(dbname=name, **config)
    try:
        yield connection
    finally:
        connection.close()
        with admin.cursor() as cur:
            cur.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
        admin.close()


@pytest.fixture
def record():
    return {
        "ID": str(uuid.uuid4()), "asset_type": "Artwork", "source_name": "Test House",
        "sale_id": "sale-1", "sale_date": "2026-10-22", "sale_title": "Test sale", "sale_url": "https://example.test/sale",
        "location": "New York", "asset_number": "12", "description_block": "Example", "image_url": "https://example.test/image",
        "asset_url": "https://example.test/art", "data_source": "auction", "artist_name": "Test Artist",
        "artist_birth": 1900, "artist_death": 1980, "medium": "Painting", "material": "Oil on canvas",
        "authorship": "By", "unit": "cm", "length": 1.5, "width": 40.0, "height": 60.0,
        "signed": "yes", "dated": "no", "titled": "yes", "artwork_title": "Example title",
        "creation_year_start": 1950, "creation_year_end": 1952,
        "provenance": "Collection", "subject_matter": "Landscape", "item_count": 1, "edition": None,
        "asset_price": [
            {"pricing_type": "low estimate", "currency": "USD", "effective_date": "2026-10-22", "amount": 100, "amount_usd": 100},
            {"pricing_type": "high estimate", "currency": "USD", "effective_date": "2026-10-22", "amount": 200, "amount_usd": 200},
        ],
    }


def initialize(conn):
    return ensure_barkr_schema(conn, PROJECT_ROOT, ALL_BARKR_TABLES, LOGGER)


def load(conn, record):
    batch = InputBatch(Path("artwork-test.json"), (record,), {"Artwork": 1})
    return local_loader.load_batches(conn, [batch], LOGGER)


def rows(conn, query, params=()):
    with conn.cursor() as cur:
        cur.execute(query, params)
        return cur.fetchall()


def test_fresh_schema_load_repeat_update_and_qa(conn, record):
    assert initialize(conn).initialized
    assert load(conn, record).inserted_records == 1
    feature = rows(conn, 'SELECT artwork_id, asset_listing_id, creation_year_start, creation_year_end, signed, dated FROM "ArtworkFeatures"')[0]
    assert feature[2:] == (1950, 1952, True, False)
    assert rows(conn, 'SELECT asset_price_id FROM "AssetListing"') == [(None,)]
    prices = rows(conn, 'SELECT asset_price_id FROM "AssetPrice" ORDER BY asset_price_id')
    assert len(prices) == 2
    assert load(conn, record).reused_records == 1
    assert rows(conn, 'SELECT asset_price_id FROM "AssetPrice" ORDER BY asset_price_id') == prices
    assert len(rows(conn, 'SELECT * FROM "ArtworkFeatures"')) == 1
    assert not initialize(conn).initialized
    batch = InputBatch(Path("artwork-test.json"), (record,), {"Artwork": 1})
    summary = verify_batches(conn, [batch])
    assert summary.records_found == 1
    assert {"source_name", "sale_title", "sale_url", "asset_number", "asset_url", "creation_year_start", "creation_year_end", "data_source"}.issubset(
        {row["field"] for row in summary.rows}
    )
    failures = [row for row in summary.rows if row["status"] != "PASS"]
    assert not failures, [(row.get("json_key"), row["status"], row.get("message")) for row in failures]
    updated = copy.deepcopy(record)
    updated["asset_price"] = [updated["asset_price"][0]]
    updated["asset_price"][0]["amount"] = 110
    assert load(conn, updated).reused_records == 1
    assert rows(conn, 'SELECT amount FROM "AssetPrice"') == [(110,)]
    assert rows(conn, 'SELECT artwork_id, asset_listing_id FROM "ArtworkFeatures"') == [feature[:2]]


def test_workbook_fields_are_compared_by_qa(conn, record):
    initialize(conn)
    assert load(conn, record).inserted_records == 1
    with conn:
        with conn.cursor() as cur:
            cur.execute('UPDATE "Source" SET source_name=\'Different source\'')
            cur.execute('UPDATE "ArtworkFeatures" SET creation_year_end=1901')
    batch = InputBatch(Path("artwork-test.json"), (record,), {"Artwork": 1})
    summary = verify_batches(conn, [batch])
    failed_fields = {row["field"] for row in summary.rows if row["status"] == "FAIL"}
    assert {"source_name", "creation_year_end"}.issubset(failed_fields)


def test_failed_record_rolls_back_prices_lookups_and_feature_update(conn, record):
    initialize(conn)
    assert load(conn, record).inserted_records == 1
    before = rows(conn, 'SELECT * FROM "AssetPrice" ORDER BY asset_price_id')
    broken = copy.deepcopy(record)
    broken["asset_price"][0]["amount"] = 999
    broken["medium"] = "New medium that must roll back"
    broken["signed"] = "sometimes"
    assert load(conn, broken).failed_records == 1
    assert rows(conn, 'SELECT * FROM "AssetPrice" ORDER BY asset_price_id') == before
    assert not rows(conn, 'SELECT 1 FROM "ArtworkMedium" WHERE medium=%s', (broken["medium"],))


def test_partial_database_preserves_existing_artist(conn, record):
    artist_id = str(uuid.uuid4())
    with conn:
        with conn.cursor() as cur:
            cur.execute('CREATE TABLE "Artist" (artist_id uuid PRIMARY KEY, artist_name varchar(255) NOT NULL, artist_birth integer, artist_death integer)')
            cur.execute('INSERT INTO "Artist" VALUES (%s,%s,%s,%s)', (artist_id, record["artist_name"], 1900, 1980))
    assert initialize(conn).initialized
    assert load(conn, record).inserted_records == 1
    assert rows(conn, 'SELECT artist_id FROM "Artist"') == [(artist_id,)]


def test_legacy_explicit_lookup_ids_do_not_collide_with_new_identity_values(conn, record):
    initialize(conn)
    with conn:
        with conn.cursor() as cur:
            cur.execute('INSERT INTO "Currency" (currency_id,currency_code) VALUES (1,\'EUR\')')
    initialize(conn)
    assert load(conn, record).inserted_records == 1
    assert rows(conn, 'SELECT currency_id FROM "Currency" WHERE currency_code=\'USD\'')[0][0] > 1


def test_legacy_artwork_rows_are_preserved_and_reused_on_reload(conn, record):
    initialize(conn)
    assert load(conn, record).inserted_records == 1
    feature_id, listing_id = rows(conn, 'SELECT artwork_id, asset_listing_id FROM "ArtworkFeatures"')[0]
    # Simulate a populated pre-Workbook ArtworkFeatures table and processing ID.
    with conn:
        with conn.cursor() as cur:
            cur.execute('ALTER TABLE "ArtworkFeatures" DROP CONSTRAINT "ArtworkFeatures_asset_listing_id_fkey"')
            cur.execute('ALTER TABLE "ArtworkFeatures" RENAME COLUMN asset_listing_id TO auction_lot_id')
            cur.execute('INSERT INTO "AuctionHouse" (auction_house_id, auction_house) VALUES (1,\'Legacy house\')')
            cur.execute('INSERT INTO "AuctionSale" (auction_sale_id,json_sale_id,auction_house_id,currency_id,asset_type_id,location_id) SELECT %s,\'legacy-sale\',1,(SELECT min(currency_id) FROM "Currency"),(SELECT min(asset_type_id) FROM "AssetType"),(SELECT min(location_id) FROM "Location")', (str(uuid.uuid4()),))
            cur.execute('INSERT INTO "AuctionLot" (auction_lot_id,auction_sale_id) SELECT %s,auction_sale_id FROM "AuctionSale"', (listing_id,))
            cur.execute('INSERT INTO "LotProcessing" (lot_process_id,auction_lot_id,json_id,push_date) VALUES (1,%s,%s,CURRENT_TIMESTAMP)', (listing_id, record["ID"]))
            cur.execute('DELETE FROM "AssetProcessing"')
    assert initialize(conn).initialized
    assert rows(conn, 'SELECT artwork_id, auction_lot_id, asset_listing_id FROM "ArtworkFeatures"') == [(feature_id, listing_id, None)]
    assert load(conn, record).inserted_records == 1
    linked = rows(conn, 'SELECT artwork_id, auction_lot_id, asset_listing_id FROM "ArtworkFeatures"')
    assert len(linked) == 1
    assert linked[0][:2] == (feature_id, listing_id)
    assert linked[0][2] is not None
    second = copy.deepcopy(record)
    second["ID"] = str(uuid.uuid4())
    assert load(conn, second).inserted_records == 1
    assert len(rows(conn, 'SELECT * FROM "ArtworkFeatures"')) == 2


@pytest.mark.parametrize("field,value", [("unit", "Unknown"), ("creation_year_start", 1950.5), ("signed", "unknown")])
def test_invalid_workbook_values_leave_no_partial_record(conn, record, field, value):
    initialize(conn)
    record[field] = value
    assert load(conn, record).failed_records == 1
    assert not rows(conn, 'SELECT * FROM "AssetListing"')
    assert not rows(conn, 'SELECT * FROM "AssetProcessing"')


def test_missing_unit_and_dimensions_load_without_a_lookup_placeholder(conn, record):
    initialize(conn)
    record.update(unit=None, length=None, width=None, height=None)
    assert load(conn, record).inserted_records == 1
    assert rows(conn, 'SELECT depth,width,height,unit_id FROM "ArtworkFeatures"') == [(None,None,None,None)]
    assert not rows(conn, 'SELECT * FROM "ArtworkUnit"')
    batch=InputBatch(Path('artwork-test.json'),(record,),{'Artwork':1})
    result=verify_batches(conn,[batch])
    assert not [r for r in result.rows if r['status']!='PASS']
    original=rows(conn,'SELECT artwork_id,asset_listing_id FROM "ArtworkFeatures"')
    record.update(unit='cm',width=12)
    assert load(conn,record).reused_records==1
    assert not [r for r in verify_batches(conn,[batch]).rows if r['status']!='PASS']
    record.update(unit=None,width=None)
    assert load(conn,record).reused_records==1
    assert rows(conn,'SELECT artwork_id,asset_listing_id FROM "ArtworkFeatures"')==original
    assert rows(conn,'SELECT unit_id FROM "ArtworkFeatures"')==[(None,)]


def test_unit_nullability_migration_preserves_values_and_fk_constraint(conn,record):
    initialize(conn)
    assert load(conn,record).inserted_records==1
    before=rows(conn,'SELECT * FROM "ArtworkFeatures"')
    constraints=rows(conn,"SELECT conname,pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid='public.\"ArtworkFeatures\"'::regclass ORDER BY conname")
    with conn:
        with conn.cursor() as cur:cur.execute('ALTER TABLE "ArtworkFeatures" ALTER COLUMN unit_id SET NOT NULL')
    assert initialize(conn).initialized
    assert rows(conn,'SELECT * FROM "ArtworkFeatures"')==before
    assert rows(conn,"SELECT conname,pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid='public.\"ArtworkFeatures\"'::regclass ORDER BY conname")==constraints
    assert not initialize(conn).initialized


@pytest.mark.parametrize('unit',[None,'N/A'])
def test_missing_unit_with_any_dimension_is_rejected(conn,record,unit):
    initialize(conn)
    record['unit']=unit
    assert load(conn,record).failed_records==1
    assert not rows(conn,'SELECT * FROM "AssetProcessing"')


def test_qa_detects_dropped_unit_reference_with_dimensions(conn,record):
    initialize(conn)
    assert load(conn,record).inserted_records==1
    with conn:
        with conn.cursor() as cur:cur.execute('UPDATE "ArtworkFeatures" SET unit_id=NULL')
    batch=InputBatch(Path('artwork-test.json'),(record,),{'Artwork':1})
    assert any(r.get('field')=='unit' and r['status']=='FAIL' for r in verify_batches(conn,[batch]).rows)
    cloud_batch=InputBatch(Path('cloud.json'),({'ID':record['ID'],'asset_type':'Artwork'},),{'Artwork':1},source_available=False,source_name='GOOGLE_CLOUD_SQL')
    assert any(r.get('field')=='unit' and r['status']=='FAIL' for r in verify_batches(conn,[cloud_batch]).rows)
