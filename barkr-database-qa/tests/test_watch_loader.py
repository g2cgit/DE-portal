import json
import re
import uuid
from pathlib import Path

import pytest

from src import local_loader
from src.input_validator import load_and_validate_input_file
from src.watch_loader import BOOLEAN_FIELDS, LOOKUPS, prepare_watch


@pytest.fixture
def watch_record():
    return {
        "ID": str(uuid.uuid4()), "asset_type": "Watch", "source_name": "Freemans", "sale_id": "watch-sale",
        "sale_date": "2026-10-23", "sale_title": "Watches", "sale_url": "https://example.test/sale",
        "location": "New York", "asset_number": "21", "asset_url": "https://example.test/watch", "data_source": "auction",
        "brand": "Test Brand", "model": "Test Model", "case_material": "Steel", "band_material": "Leather",
        "dial_color": "Blue", "gold_type": "Yellow gold", "ref_no": "000123", "year_manufactured": 2020,
        "box": 1, "papers": 0, "gold_present": 0, "diamonds": 1, "karats": None, "diamonds_quantity": 3,
        "case_size": "24 x 25", "condition": "very good", "asset_price": [
            {"pricing_type": "low_estimate", "currency": "USD", "effective_date": "2026-10-23", "amount": 100, "amount_usd": 100},
            {"pricing_type": "high_estimate", "currency": "USD", "effective_date": "2026-10-23", "amount": 200, "amount_usd": 200},
            {"pricing_type": "premium_price", "currency": "USD", "effective_date": "2026-10-23", "amount": 150, "amount_usd": 150}],
    }


def test_direct_source_text_is_preserved(watch_record):
    watch_record.update(ref_no=' 000123 ',case_size=' 24 x 25 ',brand=' Test Brand ')
    _, values=prepare_watch(watch_record)
    assert values['reference_number']==' 000123 '
    assert values['case_size']==' 24 x 25 '
    assert values['brand']==' Test Brand '


def test_values_and_literal_box_papers_mapping(watch_record):
    normalized, values = prepare_watch(watch_record)
    assert normalized['data_source'] == 'Auction'
    assert watch_record['data_source'] == 'auction'
    assert values['box'] is True and values['papers'] is False
    assert values['gold_present'] is False and values['diamonds'] is True
    assert values['reference_number'] == '000123'
    assert values['case_size'] == '24 x 25'
    assert values['karats'] is None


@pytest.mark.parametrize('field', ['brand','model','case_material','band_material','dial_color','gold_type'])
def test_missing_lookup_attribute_stays_null(watch_record, field):
    watch_record[field] = None
    _, values=prepare_watch(watch_record)
    assert values[field] is None


@pytest.mark.parametrize('field', BOOLEAN_FIELDS)
@pytest.mark.parametrize('value', [2,-1,'1',True,1.0])
def test_boolean_requires_literal_binary_integer(watch_record,field,value):
    watch_record[field] = value
    with pytest.raises(ValueError,match=f'{field} must be the integer 0 or 1'):
        prepare_watch(watch_record)


@pytest.mark.parametrize('field', BOOLEAN_FIELDS)
def test_missing_boolean_stays_null_instead_of_false(watch_record,field):
    watch_record[field]=None
    _,values=prepare_watch(watch_record)
    assert values[field] is None


@pytest.mark.parametrize('marker',['nan',' NULL ','None',''])
def test_optional_missing_markers_normalize_to_null_without_changing_source(watch_record,marker):
    watch_record.update(model=marker,condition=marker,box=marker,karats=marker)
    normalized,values=prepare_watch(watch_record)
    assert all(values[k] is None for k in ['model','condition','box','karats'])
    assert normalized['model'] is None
    assert watch_record['model']==marker


@pytest.mark.parametrize('field,value', [('condition','fair'),('year_manufactured',2020.5),('diamonds_quantity',1.5),('ref_no','x'*256)])
def test_invalid_non_null_values_fail(watch_record,field,value):
    watch_record[field]=value
    with pytest.raises(ValueError):prepare_watch(watch_record)


def test_input_normalization_preserves_source_file(tmp_path,watch_record):
    path=tmp_path/'watch.json'
    path.write_text(json.dumps([watch_record]))
    original=path.read_bytes()
    batch=load_and_validate_input_file(path)
    assert batch.records[0]['data_source']=='Auction'
    assert path.read_bytes()==original


def test_all_workbook_columns_have_schema_destinations():
    project=Path(__file__).resolve().parents[1]
    guide=json.loads((project/'config/sot_feature_rules/watch.json').read_text(encoding='utf-8'))
    ddl=(project/'verified-barkr-database.sql').read_text(encoding='utf-8')
    assert guide['process_workbook']=='Watch (1).xlsx'
    assert guide['process_sheet']=='WatchV2'
    assert len(guide['mappings'])==guide['mapping_count']==67
    assert {m['process_source_row'] for m in guide['mappings']}==set(range(2,69))
    assert len({m['db_table'] for m in guide['mappings']})==16
    for mapping in guide['mappings']:
        body=re.search(rf'CREATE TABLE public\."{mapping["db_table"]}" \((.*?)\n\);',ddl,re.S)
        assert body and re.search(rf'^\s+{mapping["db_column"]}\s',body[1],re.M),mapping
    for key in ['watch_id','push_date','sale_event_id','asset_listing_id']:
        assert not any(m['json_key']==key for m in guide['mappings'])
    assert (project/'sql/schema.sql').read_text(encoding='utf-8')==ddl
    assert 'FOREIGN KEY (asset_listing_id) REFERENCES public."AssetListing"' in ddl
    body=re.search(r'CREATE TABLE public\."WatchFeatures" \((.*?)\n\);',ddl,re.S)[1]
    for field in [*BOOLEAN_FIELDS,*(pk for pk,_ in LOOKUPS.values())]:
        assert not re.search(rf'^\s+{field} .*NOT NULL',body,re.M)
    assert 'asset_listing_id uuid NOT NULL' in body
    assert all(f['nullable'] for k,f in guide['features'].items() if k in BOOLEAN_FIELDS or f['db_table'] in LOOKUPS)


def test_watch_routes_to_workbook_loader(monkeypatch,watch_record):
    class Cursor:
        def __enter__(self):return self
        def __exit__(self,*_):pass
    class Connection:
        def cursor(self):return Cursor()
    calls=[]
    monkeypatch.setattr(local_loader,'load_watch',lambda _cur,r:calls.append(r))
    monkeypatch.setattr(local_loader,'_lookup_sale',lambda *_:pytest.fail('Legacy auction loader used'))
    local_loader._load_record(Connection(),watch_record)
    assert calls==[watch_record]
