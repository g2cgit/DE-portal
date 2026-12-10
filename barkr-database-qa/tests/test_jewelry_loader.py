import copy
import json
import re
import uuid
from pathlib import Path

import pytest

from src.jewelry_loader import LOOKUPS, prepare_jewelry, normalize_jewelry_record
from src.input_validator import load_and_validate_input_file, InputValidationError


@pytest.fixture
def jewelry_record():
    return {
        "ID": str(uuid.uuid4()), "asset_type": "Jewelry", "source_name": "Test House", "sale_id": "jewelry-sale",
        "sale_date": "2026-10-23", "sale_title": "Test sale", "sale_url": "https://example.test/sale",
        "location": "New York", "asset_number": "1", "asset_url": "https://example.test/item", "data_source": "auction",
        "brand_identifier": "Test Brand", "model_identifier": "Test Model", "collection_identifier": "Test Collection",
        "country_of_origin": "Test Country", "primary_metal_type": "Gold", "primary_purity": "18K", "primary_color": "White",
        "gemstone_type": "Ruby", "gemstone_carat": 1.2, "gemstone_shape": "Oval", "gemstone_color": "Red", "gemstone_clarity": None,
        "diamond_type": "Natural", "diamond_certificate": "1", "diamond_potential": "0", "diamond_certification": "GIA",
        "diamond_flouresence": "Faint", "pearl_type": "Akoya", "pearl_diameter": 7.5, "pearl_color": "White", "pearl_luster": "High",
        "enamel_primary_color": "Blue", "enamel_secondary_color": None, "product_name": "Test Jewel", "report_number": "000123",
        "diamond_mounted": "1", "item_count": "1", "gemstone_count": "1", "diamond_count": "2", "pearl_count": "1",
        "gemstone_measurements": "5 x 4 mm", "asset_price": [
            {"pricing_type": "low estimate", "currency": "USD", "effective_date": "2026-10-23", "amount": 100, "amount_usd": 100},
            {"pricing_type": "high estimate", "currency": "USD", "effective_date": "2026-10-23", "amount": 200, "amount_usd": 200}],
    }


def test_new_fields_types_and_spelling_alias_are_preserved(jewelry_record):
    normalized, values = prepare_jewelry(jewelry_record)
    assert normalized["data_source"] == "Auction"
    assert normalized["diamond_floresence"] == "Faint"
    assert values["diamond_certificate"] == 1
    assert values["diamond_certification"] == "GIA"
    assert values["diamond_potential"] == 0
    assert values["pearl_diameter"] == 7.5
    assert values["report_number"] == "000123"
    assert values["diamond_mounted"] == 1
    assert jewelry_record["data_source"] == "auction"


@pytest.mark.parametrize("table", LOOKUPS)
def test_missing_lookup_attributes_are_preserved_as_null(jewelry_record, table):
    _, fields = LOOKUPS[table]
    for field in fields:
        jewelry_record[field] = None
    if table == "JewelryDiamond":
        jewelry_record['diamond_flouresence'] = None
    _, values = prepare_jewelry(jewelry_record)
    assert all(values[field] is None for field in fields)


@pytest.mark.parametrize("field", ["diamond_certificate", "diamond_potential", "diamond_mounted", "item_count"])
def test_fractional_integer_values_are_rejected(jewelry_record, field):
    jewelry_record[field] = "1.5"
    with pytest.raises(ValueError, match="finite integer"):
        prepare_jewelry(jewelry_record)


def test_conflicting_fluorescence_aliases_fail_instead_of_silently_overwriting(tmp_path, jewelry_record):
    jewelry_record["diamond_floresence"] = "Strong"
    path = tmp_path / "jewelry.json"
    path.write_text(json.dumps([jewelry_record]))
    with pytest.raises(InputValidationError, match="Conflicting"):
        load_and_validate_input_file(path)


def test_all_116_workbook_mappings_resolve_to_local_sql():
    project = Path(__file__).resolve().parents[1]
    rules = json.loads((project / "config/sot_feature_rules/jewelry.json").read_text(encoding="utf-8"))
    ddl = (project / "verified-barkr-database.sql").read_text(encoding="utf-8")
    assert rules["process_sheet"] == "JewelryV2"
    assert rules["mapping_count"] == len(rules["mappings"]) == 116
    assert {m["process_source_row"] for m in rules["mappings"]} == set(range(2, 118))
    for mapping in rules["mappings"]:
        body = re.search(rf'CREATE TABLE public\."{mapping["db_table"]}" \((.*?)\n\);', ddl, re.S)
        assert body and re.search(rf'^\s+{mapping["db_column"]}\s', body[1], re.M), mapping
    assert (project / "sql/schema.sql").read_text(encoding="utf-8") == ddl
    feature_body = re.search(r'CREATE TABLE public\."JewelryFeatures" \((.*?)\n\);', ddl, re.S)[1]
    for fk, _ in LOOKUPS.values():
        assert re.search(rf'^\s+{fk} bigint,', feature_body, re.M)
        assert next(m for m in rules['mappings'] if m['db_table']=='JewelryFeatures' and m['db_column']==fk)['db_nullable']
    assert 'asset_listing_id uuid NOT NULL' in feature_body


def test_full_diamond_lookup_includes_both_certificate_flags():
    assert {"diamond_certificate", "diamond_potential", "diamond_certification", "diamond_fluorescence"}.issubset(LOOKUPS["JewelryDiamond"][1])
