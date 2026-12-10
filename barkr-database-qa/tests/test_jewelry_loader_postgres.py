import copy
import logging
from pathlib import Path

from test_artwork_loader_postgres import conn, initialize, rows
from test_jewelry_loader import jewelry_record
from src.input_validator import InputBatch
from src.jewelry_loader import LOOKUPS, normalize_jewelry_record
from src.local_loader import load_batches
from src.db_verifier import verify_batches


def batch(record):
    return InputBatch(Path("jewelry-test.json"), (normalize_jewelry_record(record),), {"Jewelry": 1})


def load(conn, record):
    return load_batches(conn, [batch(record)], logging.getLogger(__name__))


def test_jewelry_load_readback_identities_prices_and_repeat(conn, jewelry_record):
    initialize(conn)
    assert load(conn, jewelry_record).inserted_records == 1
    feature = rows(conn, 'SELECT jewelry_id,asset_listing_id,report_number,diamond_mounted FROM "JewelryFeatures"')[0]
    assert isinstance(feature[0], int)
    assert feature[2:] == ("000123", 1)
    assert rows(conn, 'SELECT diamond_certificate,diamond_potential,diamond_certification,diamond_fluorescence FROM "JewelryDiamond"') == [(1,0,"GIA","Faint")]
    assert rows(conn, 'SELECT pearl_diameter FROM "JewelryPearl"') == [(7.5,)]
    assert rows(conn, 'SELECT data_source FROM "DataSource"') == [("Auction",)]
    assert len(rows(conn, 'SELECT * FROM "AssetPrice"')) == 2
    assert rows(conn, 'SELECT asset_price_id FROM "AssetListing"') == [(None,)]
    price_ids = rows(conn, 'SELECT asset_price_id FROM "AssetPrice" ORDER BY asset_price_id')
    assert load(conn, jewelry_record).reused_records == 1
    assert rows(conn, 'SELECT jewelry_id,asset_listing_id FROM "JewelryFeatures"') == [feature[:2]]
    assert rows(conn, 'SELECT asset_price_id FROM "AssetPrice" ORDER BY asset_price_id') == price_ids
    summary = verify_batches(conn, [batch(jewelry_record)])
    assert summary.records_found == 1
    failures = [r for r in summary.rows if r['status'] != 'PASS']
    assert not failures, [(r.get('field'),r['status'],r.get('message')) for r in failures]
    assert {'diamond_certificate','diamond_potential','pearl_diameter','diamond_floresence','source_name','data_source'}.issubset({r.get('field') for r in summary.rows})


def test_invalid_integer_rolls_back_without_changing_existing_listing(conn, jewelry_record):
    initialize(conn)
    assert load(conn, jewelry_record).inserted_records == 1
    before = rows(conn, 'SELECT * FROM "AssetPrice" ORDER BY asset_price_id')
    invalid = copy.deepcopy(jewelry_record)
    invalid['diamond_certificate'] = '1.5'
    invalid['asset_price'][0]['amount'] = 999
    assert load(conn, invalid).failed_records == 1
    assert rows(conn, 'SELECT * FROM "AssetPrice" ORDER BY asset_price_id') == before


def empty_lookups(record):
    empty = copy.deepcopy(record)
    for _, fields in LOOKUPS.values():
        for field in fields:
            empty[field] = None
    empty['diamond_flouresence'] = None
    return empty


def test_all_empty_groups_load_with_null_fks_no_lookup_rows_and_honest_report(conn, jewelry_record):
    initialize(conn)
    record = empty_lookups(jewelry_record)
    assert load(conn, record).inserted_records == 1
    columns = ','.join(f'"{fk}"' for fk, _ in LOOKUPS.values())
    assert rows(conn, f'SELECT {columns} FROM "JewelryFeatures"') == [(None,) * len(LOOKUPS)]
    for table in LOOKUPS:
        assert not rows(conn, f'SELECT * FROM "{table}"')
    result = verify_batches(conn, [batch(record)])
    assert result.records_found == 1
    assert not [r for r in result.rows if r['status'] != 'PASS']
    null_checks = [r for r in result.rows if r.get('source_table')=='JewelryFeatures' and r.get('referenced_table') in LOOKUPS]
    assert null_checks
    assert all(r['foreign_key_value'] is None and 'NULL reference preserved' in r['message'] for r in null_checks)


def test_partial_groups_and_reload_transitions_keep_values_without_placeholders(conn, jewelry_record):
    initialize(conn)
    empty = empty_lookups(jewelry_record)
    # Missing keys are also missing source data, not a reason to invent rows.
    empty.pop('pearl_type')
    empty.pop('model_identifier')
    assert load(conn, empty).inserted_records == 1
    feature_id = rows(conn, 'SELECT jewelry_id,asset_listing_id FROM "JewelryFeatures"')
    assert not [r for r in verify_batches(conn,[batch(empty)]).rows if r['status']!='PASS']
    partial = copy.deepcopy(empty)
    partial.update(pearl_diameter=7.5,diamond_certificate=0,primary_metal_type='Gold')
    assert load(conn, partial).reused_records == 1
    assert rows(conn, 'SELECT pearl_type,pearl_diameter,pearl_color,pearl_luster FROM "JewelryPearl"') == [(None,7.5,None,None)]
    assert rows(conn, 'SELECT diamond_type,diamond_certificate FROM "JewelryDiamond"') == [(None,0)]
    assert not [r for r in verify_batches(conn,[batch(partial)]).rows if r['status']!='PASS']
    assert load(conn, empty).reused_records == 1
    assert rows(conn, 'SELECT jewelry_id,asset_listing_id FROM "JewelryFeatures"') == feature_id
    assert rows(conn, 'SELECT pearl_id,diamond_id,primary_id FROM "JewelryFeatures"') == [(None,None,None)]
    # Existing lookup data is retained even when this listing stops referencing it.
    assert len(rows(conn, 'SELECT * FROM "JewelryPearl"')) == 1


def test_existing_required_lookup_fks_are_relaxed_without_losing_data_or_constraints(conn, jewelry_record):
    initialize(conn)
    assert load(conn, jewelry_record).inserted_records == 1
    before = rows(conn, 'SELECT * FROM "JewelryFeatures"')
    constraints = rows(conn, "SELECT conname,pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid='public.\"JewelryFeatures\"'::regclass ORDER BY conname")
    with conn:
        with conn.cursor() as cur:
            for fk, _ in LOOKUPS.values():
                cur.execute(f'ALTER TABLE "JewelryFeatures" ALTER COLUMN "{fk}" SET NOT NULL')
    assert initialize(conn).initialized
    assert rows(conn, 'SELECT * FROM "JewelryFeatures"') == before
    assert rows(conn, "SELECT conname,pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid='public.\"JewelryFeatures\"'::regclass ORDER BY conname") == constraints
    assert not initialize(conn).initialized
    assert load(conn, empty_lookups(jewelry_record)).reused_records == 1


def test_qa_rejects_null_fk_when_source_has_data_and_rejects_spurious_lookup(conn, jewelry_record):
    initialize(conn)
    assert load(conn, jewelry_record).inserted_records == 1
    with conn:
        with conn.cursor() as cur:
            cur.execute('UPDATE "JewelryFeatures" SET pearl_id=NULL')
    result = verify_batches(conn,[batch(jewelry_record)])
    assert any(r['status']=='FAIL' and r.get('field')=='pearl_type' and 'reference is NULL' in r['message'] for r in result.rows)
    assert load(conn, jewelry_record).reused_records == 1
    empty = empty_lookups(jewelry_record)
    result = verify_batches(conn,[batch(empty)])
    assert any(r['status']=='FAIL' and r.get('field')=='model_identifier' and 'should be NULL' in r['message'] for r in result.rows)


def test_different_certificate_flags_are_distinct_diamond_lookup_rows(conn, jewelry_record):
    import uuid
    initialize(conn)
    assert load(conn, jewelry_record).inserted_records == 1
    another = copy.deepcopy(jewelry_record)
    another['ID'] = str(uuid.uuid4())
    another['diamond_certificate'] = 0
    assert load(conn, another).inserted_records == 1
    assert len(rows(conn, 'SELECT * FROM "JewelryDiamond"')) == 2
    result = verify_batches(conn, [batch(another)])
    assert not [r for r in result.rows if r['status'] != 'PASS']


def test_existing_legacy_columns_are_migrated_without_deleting_rows(conn, jewelry_record):
    initialize(conn)
    assert load(conn, jewelry_record).inserted_records == 1
    original_id = rows(conn, 'SELECT jewelry_id FROM "JewelryFeatures"')[0][0]
    with conn:
        with conn.cursor() as cur:
            cur.execute('ALTER TABLE "JewelryFeatures" DROP CONSTRAINT "JewelryFeatures_asset_listing_id_fkey"')
            cur.execute('ALTER TABLE "JewelryFeatures" RENAME COLUMN asset_listing_id TO auction_lot_id')
            cur.execute('ALTER TABLE "JewelryDiamond" DROP COLUMN diamond_certificate, DROP COLUMN diamond_potential')
            cur.execute('ALTER TABLE "JewelryPearl" DROP COLUMN pearl_diameter')
    assert initialize(conn).initialized
    assert rows(conn, 'SELECT jewelry_id,asset_listing_id FROM "JewelryFeatures"') == [(original_id,None)]
    assert rows(conn, 'SELECT diamond_certificate,diamond_potential FROM "JewelryDiamond"') == [(None,None)]
    assert not initialize(conn).initialized


def test_legacy_jewelry_feature_is_reused_when_its_json_id_is_reloaded(conn, jewelry_record):
    import uuid
    initialize(conn)
    assert load(conn, jewelry_record).inserted_records == 1
    feature_id, old_listing = rows(conn, 'SELECT jewelry_id,asset_listing_id FROM "JewelryFeatures"')[0]
    with conn:
        with conn.cursor() as cur:
            cur.execute('ALTER TABLE "JewelryFeatures" DROP CONSTRAINT "JewelryFeatures_asset_listing_id_fkey"')
            cur.execute('ALTER TABLE "JewelryFeatures" RENAME COLUMN asset_listing_id TO auction_lot_id')
            cur.execute('INSERT INTO "AuctionHouse" (auction_house_id,auction_house) VALUES (1,\'Legacy house\')')
            sale_id = str(uuid.uuid4())
            cur.execute('INSERT INTO "AuctionSale" (auction_sale_id,json_sale_id,auction_house_id,currency_id,asset_type_id,location_id) SELECT %s,\'legacy\',1,(SELECT min(currency_id) FROM "Currency"),(SELECT min(asset_type_id) FROM "AssetType"),(SELECT min(location_id) FROM "Location")', (sale_id,))
            cur.execute('INSERT INTO "AuctionLot" (auction_lot_id,auction_sale_id) VALUES (%s,%s)', (old_listing,sale_id))
            cur.execute('INSERT INTO "LotProcessing" (lot_process_id,auction_lot_id,json_id,push_date) VALUES (1,%s,%s,CURRENT_TIMESTAMP)', (old_listing,jewelry_record['ID']))
            cur.execute('DELETE FROM "AssetProcessing"')
    initialize(conn)
    assert load(conn, jewelry_record).inserted_records == 1
    found = rows(conn, 'SELECT jewelry_id,auction_lot_id,asset_listing_id FROM "JewelryFeatures"')
    assert len(found) == 1
    assert found[0][:2] == (feature_id,old_listing)
    assert found[0][2] is not None


def test_qa_detects_changed_new_jewelry_columns(conn, jewelry_record):
    initialize(conn)
    assert load(conn,jewelry_record).inserted_records == 1
    with conn:
        with conn.cursor() as cur:
            cur.execute('UPDATE "JewelryDiamond" SET diamond_certificate=0,diamond_potential=1')
            cur.execute('UPDATE "JewelryPearl" SET pearl_diameter=10')
    result = verify_batches(conn,[batch(jewelry_record)])
    failed = {row.get('field') for row in result.rows if row['status']=='FAIL'}
    assert {'diamond_certificate','diamond_potential','pearl_diameter'}.issubset(failed)
