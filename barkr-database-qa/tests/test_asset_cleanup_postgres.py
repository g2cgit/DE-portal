"""Selected cleanup tests run only against the disposable localhost fixture."""
import uuid
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
import psycopg2
from psycopg2 import sql

from test_artwork_loader_postgres import conn
from src.asset_cleanup import build_plan, execute_plan


SELECTED = ('watch', 'jewelry', 'card', 'jet', 'memorabilia')


def cli_module():
    path=Path(__file__).resolve().parents[1]/'scripts/delete_asset_data.py'
    spec=importlib.util.spec_from_file_location('cleanup_cli_test',path)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def seed(conn):
    ids = {}
    with conn:
        with conn.cursor() as cur:
            cur.execute('''CREATE TABLE "AssetType" (asset_type_id int PRIMARY KEY,asset_type text);
                CREATE TABLE "Source" (source_name_id int PRIMARY KEY,source_name text);
                CREATE TABLE "SaleEvent" (sale_event_id uuid PRIMARY KEY,asset_type_id int REFERENCES "AssetType",source_name_id int REFERENCES "Source");
                CREATE TABLE "AssetListing" (asset_listing_id uuid PRIMARY KEY,sale_event_id uuid REFERENCES "SaleEvent",asset_price_id uuid);
                CREATE TABLE "AssetPrice" (asset_price_id uuid PRIMARY KEY,asset_listing_id uuid REFERENCES "AssetListing",amount numeric);
                ALTER TABLE "AssetListing" ADD FOREIGN KEY (asset_price_id) REFERENCES "AssetPrice";
                CREATE TABLE "AssetProcessing" (json_id uuid PRIMARY KEY,asset_listing_id uuid REFERENCES "AssetListing");
                CREATE TABLE "AuctionSale" (auction_sale_id uuid PRIMARY KEY,asset_type_id int REFERENCES "AssetType");
                CREATE TABLE "AuctionLot" (auction_lot_id uuid PRIMARY KEY,auction_sale_id uuid REFERENCES "AuctionSale");
                CREATE TABLE "LotProcessing" (json_id uuid PRIMARY KEY,auction_lot_id uuid REFERENCES "AuctionLot");
                CREATE TABLE "WatchBrandModel" (brand_model_id int PRIMARY KEY,brand text,model text);
                CREATE TABLE qa_runs (id int PRIMARY KEY,report text);
                INSERT INTO "Source" VALUES (1,'Shared source');
                INSERT INTO "WatchBrandModel" VALUES (1,'Shared brand','Shared model');
                INSERT INTO qa_runs VALUES (1,'Retained history');''')
            for table in ('ArtworkFeatures','WatchFeatures','JewelryFeatures','CardFeatures','JetFeatures','MemorabiliaFeatures'):
                cur.execute(sql.SQL('CREATE TABLE {} (id uuid PRIMARY KEY,asset_listing_id uuid REFERENCES "AssetListing",auction_lot_id uuid REFERENCES "AuctionLot",value text)').format(sql.Identifier(table)))
            cur.execute('CREATE TABLE "FeatureDetail" (id int PRIMARY KEY,watch_id uuid REFERENCES "WatchFeatures"(id),value text)')
            for index, asset in enumerate(('Artwork','Watch','Jewelry','Card','Jet','Memorabilia'), 1):
                cur.execute('INSERT INTO "AssetType" VALUES (%s,%s)', (index,asset))
                old_sale, lot = str(uuid.uuid4()), str(uuid.uuid4())
                cur.execute('INSERT INTO "AuctionSale" VALUES (%s,%s)', (old_sale,index))
                cur.execute('INSERT INTO "AuctionLot" VALUES (%s,%s)', (lot,old_sale))
                cur.execute('INSERT INTO "LotProcessing" VALUES (%s,%s)', (str(uuid.uuid4()),lot))
                table = asset+'Features'
                cur.execute(sql.SQL('INSERT INTO {} (id,auction_lot_id,value) VALUES (%s,%s,%s)').format(sql.Identifier(table)), (str(uuid.uuid4()),lot,'legacy '+asset))
                if asset in ('Artwork','Watch','Jewelry'):
                    event, listing, price, feature = [str(uuid.uuid4()) for _ in range(4)]
                    cur.execute('INSERT INTO "SaleEvent" VALUES (%s,%s,1)', (event,index))
                    cur.execute('INSERT INTO "AssetListing" VALUES (%s,%s,NULL)', (listing,event))
                    cur.execute('INSERT INTO "AssetPrice" VALUES (%s,%s,100)', (price,listing))
                    cur.execute('UPDATE "AssetListing" SET asset_price_id=%s WHERE asset_listing_id=%s', (price,listing))
                    cur.execute('INSERT INTO "AssetProcessing" VALUES (%s,%s)', (str(uuid.uuid4()),listing))
                    cur.execute(sql.SQL('INSERT INTO {} (id,asset_listing_id,value) VALUES (%s,%s,%s)').format(sql.Identifier(table)), (feature,listing,'current '+asset))
                    ids[asset] = (listing,feature)
            cur.execute('INSERT INTO "FeatureDetail" VALUES (1,%s,\'selected child\')', (ids['Watch'][1],))
    return ids


def snapshot(conn, table):
    with conn.cursor() as cur:
        cur.execute(sql.SQL('SELECT * FROM {} ORDER BY 1').format(sql.Identifier(table)))
        return cur.fetchall()


def test_selected_current_and_legacy_cleanup_keeps_artwork_lookups_and_history(conn):
    seed(conn)
    retained = {table:snapshot(conn,table) for table in ('ArtworkFeatures','AssetType','Source','WatchBrandModel','qa_runs')}
    with conn:
        with conn.cursor() as cur:
            plan=build_plan(cur,SELECTED)
            assert plan.counts['AssetListing']==2
            assert plan.counts['AuctionLot']==5
            assert plan.counts['ArtworkFeatures']==0
            assert plan.counts['WatchFeatures']==2
            assert plan.counts['FeatureDetail']==1
            execute_plan(cur,plan)
    for table, values in retained.items():assert snapshot(conn,table)==values
    for table in ('AssetListing','SaleEvent','AssetPrice','AssetProcessing','AuctionSale','AuctionLot','LotProcessing'):
        assert len(snapshot(conn,table))==1
    for table in ('WatchFeatures','JewelryFeatures','CardFeatures','JetFeatures','MemorabiliaFeatures','FeatureDetail'):
        assert not snapshot(conn,table)


def test_preview_operates_in_read_only_transaction_and_cannot_delete(conn):
    seed(conn)
    conn.set_session(readonly=True)
    with conn.cursor() as cur:
        cur.execute('SHOW transaction_read_only')
        assert cur.fetchone()==('on',)
        plan=build_plan(cur,('watch',))
        assert plan.counts['AssetListing']==1
        with pytest.raises(psycopg2.errors.ReadOnlySqlTransaction):execute_plan(cur,plan)
    conn.rollback()
    conn.set_session(readonly=False)
    assert len(snapshot(conn,'WatchFeatures'))==2
    assert len(snapshot(conn,'AssetListing'))==3


def test_unexpected_external_dependency_rolls_back_all_changes(conn):
    ids=seed(conn)
    with conn:
        with conn.cursor() as cur:
            cur.execute('CREATE SCHEMA extra; CREATE TABLE extra.keep (id int PRIMARY KEY,watch_id uuid REFERENCES public."WatchFeatures"(id))')
            cur.execute('INSERT INTO extra.keep VALUES (1,%s)', (ids['Watch'][1],))
    before=snapshot(conn,'AssetListing')
    with pytest.raises(psycopg2.IntegrityError):
        with conn:
            with conn.cursor() as cur:execute_plan(cur,build_plan(cur,SELECTED))
    assert snapshot(conn,'AssetListing')==before
    assert len(snapshot(conn,'FeatureDetail'))==1
    assert len(snapshot(conn,'WatchFeatures'))==2


def test_unrecognized_cycle_is_rejected_before_deleting(conn):
    seed(conn)
    with conn:
        with conn.cursor() as cur:cur.execute('ALTER TABLE "WatchFeatures" ADD COLUMN detail_id int REFERENCES "FeatureDetail"(id)')
    with conn.cursor() as cur:
        with pytest.raises(ValueError,match='cycle'):build_plan(cur,('watch',))
    assert len(snapshot(conn,'WatchFeatures'))==2


def test_cli_default_preview_is_read_only_and_retains_records(conn,monkeypatch,capsys):
    seed(conn)
    cli=cli_module()
    database=conn.info.dbname
    class ConnectionView:
        def __getattr__(self,name):return getattr(conn,name)
        def close(self):pass
    monkeypatch.setattr(cli,'load_config',lambda *_:SimpleNamespace(dbname=database))
    monkeypatch.setattr(cli,'connect',lambda *_:ConnectionView())
    monkeypatch.setattr(cli.sys,'argv',['delete_asset_data.py','--database',database,'--asset-type','watch'])
    assert cli.main()==0
    assert conn.readonly is True
    assert 'Preview only' in capsys.readouterr().out
    assert len(snapshot(conn,'WatchFeatures'))==2
    assert len(snapshot(conn,'AssetListing'))==3


def test_wrong_database_name_is_rejected_before_connecting(monkeypatch):
    cli=cli_module()
    monkeypatch.setattr(cli,'load_config',lambda *_:SimpleNamespace(dbname='reference-db'))
    monkeypatch.setattr(cli,'connect',lambda *_:pytest.fail('Unexpected database connection'))
    monkeypatch.setattr(cli.sys,'argv',['delete_asset_data.py','--database','barkr_qa','--asset-type','watch','--execute'])
    with pytest.raises(SystemExit) as exc:cli.main()
    assert exc.value.code==2
