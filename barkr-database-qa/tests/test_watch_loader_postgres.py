import copy
import logging
import uuid
from pathlib import Path

from test_artwork_loader_postgres import conn, initialize, rows
from test_watch_loader import watch_record
from src.input_validator import InputBatch
from src.watch_loader import LOOKUPS, BOOLEAN_FIELDS, normalize_watch_record
from src.local_loader import load_batches
from src.db_verifier import verify_batches


def batch(record):
    return InputBatch(Path('watch-test.json'),(normalize_watch_record(record),),{'Watch':1})


def load(conn,record):
    return load_batches(conn,[batch(record)],logging.getLogger(__name__))


def test_fresh_load_repeat_and_qa_follow_workbook(conn,watch_record):
    initialize(conn)
    watch_record.update(description_block='  Source description with trailing spaces.  ',sale_title=' Watches ',source_name=' Freemans ')
    assert load(conn,watch_record).inserted_records==1
    feature=rows(conn,'SELECT watch_id,asset_listing_id,reference_number,box,papers,gold_present,diamonds,case_size FROM "WatchFeatures"')[0]
    assert str(feature[0])!=watch_record['ID']
    assert feature[2:]==('000123',True,False,False,True,'24 x 25')
    prices=rows(conn,'SELECT asset_price_id FROM "AssetPrice" ORDER BY asset_price_id')
    assert len(prices)==3
    assert rows(conn,'SELECT asset_price_id FROM "AssetListing"')==[(None,)]
    assert rows(conn,'SELECT data_source FROM "DataSource"')==[('Auction',)]
    assert rows(conn,'SELECT description_block FROM "AssetListing"')==[(watch_record['description_block'],)]
    assert rows(conn,'SELECT sale_title FROM "SaleEvent"')==[(watch_record['sale_title'],)]
    assert not rows(conn,'SELECT * FROM "LotProcessing"')
    assert load(conn,watch_record).reused_records==1
    assert rows(conn,'SELECT watch_id,asset_listing_id FROM "WatchFeatures"')==[feature[:2]]
    assert rows(conn,'SELECT asset_price_id FROM "AssetPrice" ORDER BY asset_price_id')==prices
    result=verify_batches(conn,[batch(watch_record)])
    assert result.records_found==1
    assert not [r for r in result.rows if r['status']!='PASS']
    assert {'source_name','ref_no','box','papers','data_source'}.issubset({r.get('field') for r in result.rows})


def test_missing_gold_type_and_boolean_stay_null(conn,watch_record):
    initialize(conn)
    invalid=copy.deepcopy(watch_record)
    invalid['gold_type']=None
    assert load(conn,invalid).inserted_records==1
    assert rows(conn,'SELECT gold_type_id FROM "WatchFeatures"')==[(None,)]
    assert not rows(conn,'SELECT * FROM "WatchGoldType"')
    invalid=copy.deepcopy(watch_record)
    invalid['papers']=None
    assert load(conn,invalid).reused_records==1
    assert rows(conn,'SELECT papers FROM "WatchFeatures"')==[(None,)]
    assert not [r for r in verify_batches(conn,[batch(invalid)]).rows if r['status']!='PASS']


def test_empty_and_partial_lookups_preserve_values_and_reload_ids(conn,watch_record):
    initialize(conn)
    empty=copy.deepcopy(watch_record)
    for _,fields in LOOKUPS.values():
        for field in fields:empty[field]=None
    for field in BOOLEAN_FIELDS:empty[field]=None
    empty.pop('model')
    empty.pop('papers')
    assert load(conn,empty).inserted_records==1
    identity=rows(conn,'SELECT watch_id,asset_listing_id FROM "WatchFeatures"')
    for table in LOOKUPS:assert not rows(conn,f'SELECT * FROM "{table}"')
    assert rows(conn,'SELECT box,papers,gold_present,diamonds FROM "WatchFeatures"')==[(None,)*4]
    assert not [r for r in verify_batches(conn,[batch(empty)]).rows if r['status']!='PASS']
    partial=copy.deepcopy(empty)
    partial['brand']='Rolex'
    partial['box']=0
    assert load(conn,partial).reused_records==1
    assert rows(conn,'SELECT brand,model FROM "WatchBrandModel"')==[('Rolex',None)]
    assert not [r for r in verify_batches(conn,[batch(partial)]).rows if r['status']!='PASS']
    result=verify_batches(conn,[batch(empty)])
    assert any(r.get('field')=='brand' and r['status']=='FAIL' for r in result.rows)
    assert load(conn,empty).reused_records==1
    assert rows(conn,'SELECT watch_id,asset_listing_id FROM "WatchFeatures"')==identity
    assert rows(conn,'SELECT brand_model_id FROM "WatchFeatures"')==[(None,)]
    assert rows(conn,'SELECT brand,model FROM "WatchBrandModel"')==[('Rolex',None)]


def test_populated_source_with_null_reference_and_missing_boolean_default_are_failures(conn,watch_record):
    initialize(conn)
    assert load(conn,watch_record).inserted_records==1
    with conn:
        with conn.cursor() as cur:cur.execute('UPDATE "WatchFeatures" SET brand_model_id=NULL')
    result=verify_batches(conn,[batch(watch_record)])
    assert any(r.get('field')=='brand' and r['status']=='FAIL' and 'reference is NULL' in r['message'] for r in result.rows)
    assert load(conn,watch_record).reused_records==1
    source=copy.deepcopy(watch_record)
    source.pop('gold_present')
    result=verify_batches(conn,[batch(source)])
    assert any(r.get('field')=='gold_present' and r['status']=='FAIL' for r in result.rows)


def test_nullable_policy_migration_preserves_existing_data_and_fk_constraints(conn,watch_record):
    initialize(conn)
    assert load(conn,watch_record).inserted_records==1
    before=rows(conn,'SELECT * FROM "WatchFeatures"')
    constraints=rows(conn,"SELECT conname,pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid='public.\"WatchFeatures\"'::regclass ORDER BY conname")
    with conn:
        with conn.cursor() as cur:
            for field in [*BOOLEAN_FIELDS,*(pk for pk,_ in LOOKUPS.values())]:
                cur.execute(f'ALTER TABLE "WatchFeatures" ALTER COLUMN "{field}" SET NOT NULL')
            cur.execute('ALTER TABLE "WatchBrandModel" ALTER COLUMN brand SET NOT NULL, ALTER COLUMN model SET NOT NULL')
    assert initialize(conn).initialized
    assert rows(conn,'SELECT * FROM "WatchFeatures"')==before
    assert rows(conn,"SELECT conname,pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid='public.\"WatchFeatures\"'::regclass ORDER BY conname")==constraints
    assert not initialize(conn).initialized
    missing=copy.deepcopy(watch_record)
    missing.update(model=None,box=None,gold_type=None)
    assert load(conn,missing).reused_records==1


def test_same_brand_different_model_is_distinct_and_readback_detects_changes(conn,watch_record):
    initialize(conn)
    assert load(conn,watch_record).inserted_records==1
    other=copy.deepcopy(watch_record)
    other.update(ID=str(uuid.uuid4()),model='Other Model')
    assert load(conn,other).inserted_records==1
    assert len(rows(conn,'SELECT * FROM "WatchBrandModel"'))==2
    assert not [r for r in verify_batches(conn,[batch(other)]).rows if r['status']!='PASS']
    with conn:
        with conn.cursor() as cur:cur.execute('UPDATE "WatchFeatures" SET reference_number=\'wrong\',box=false,papers=true')
    failed={r.get('field') for r in verify_batches(conn,[batch(other)]).rows if r['status']=='FAIL'}
    assert {'ref_no','box','papers'}.issubset(failed)


def test_legacy_listing_link_is_added_and_reload_reuses_original_watch_id(conn,watch_record):
    initialize(conn)
    assert load(conn,watch_record).inserted_records==1
    watch_id,old_listing=rows(conn,'SELECT watch_id,asset_listing_id FROM "WatchFeatures"')[0]
    sale_id=str(uuid.uuid4())
    with conn:
        with conn.cursor() as cur:
            cur.execute('ALTER TABLE "WatchFeatures" DROP CONSTRAINT "WatchFeatures_asset_listing_id_fkey"')
            cur.execute('ALTER TABLE "WatchFeatures" RENAME COLUMN asset_listing_id TO auction_lot_id')
            cur.execute('INSERT INTO "AuctionHouse" (auction_house_id,auction_house) VALUES (1,\'Legacy\')')
            cur.execute('INSERT INTO "AuctionSale" (auction_sale_id,json_sale_id,auction_house_id,currency_id,asset_type_id,location_id) SELECT %s,\'legacy\',1,(SELECT min(currency_id) FROM "Currency"),(SELECT min(asset_type_id) FROM "AssetType"),(SELECT min(location_id) FROM "Location")',(sale_id,))
            cur.execute('INSERT INTO "AuctionLot" (auction_lot_id,auction_sale_id) VALUES (%s,%s)',(old_listing,sale_id))
            cur.execute('INSERT INTO "LotProcessing" (lot_process_id,auction_lot_id,json_id,push_date) VALUES (1,%s,%s,CURRENT_TIMESTAMP)',(old_listing,watch_record['ID']))
            cur.execute('DELETE FROM "AssetProcessing"')
    assert initialize(conn).initialized
    assert rows(conn,'SELECT watch_id,auction_lot_id,asset_listing_id FROM "WatchFeatures"')==[(watch_id,old_listing,None)]
    assert not initialize(conn).initialized
    assert load(conn,watch_record).inserted_records==1
    result=rows(conn,'SELECT watch_id,auction_lot_id,asset_listing_id FROM "WatchFeatures"')
    assert len(result)==1 and result[0][:2]==(watch_id,old_listing) and result[0][2] is not None


def test_lookup_sequence_lag_is_repaired_without_changing_ids(conn,watch_record):
    initialize(conn)
    assert load(conn,watch_record).inserted_records==1
    with conn:
        with conn.cursor() as cur:
            cur.execute('INSERT INTO "WatchBrandModel" (brand_model_id,brand,model) VALUES (1000,\'Legacy\',\'Legacy\')')
    initialize(conn)
    other=copy.deepcopy(watch_record)
    other.update(ID=str(uuid.uuid4()),model='New model')
    assert load(conn,other).inserted_records==1
    assert rows(conn,'SELECT brand_model_id FROM "WatchBrandModel" WHERE model=\'New model\'')[0][0]>1000


def test_unknown_fallback_does_not_pass_null_watch_source(conn,watch_record):
    initialize(conn)
    unknown=copy.deepcopy(watch_record)
    unknown['model']='Unknown'
    assert load(conn,unknown).inserted_records==1
    source=copy.deepcopy(unknown)
    source['model']=None
    result=verify_batches(conn,[batch(source)])
    assert any(r.get('field')=='model' and r['status']=='FAIL' for r in result.rows)
