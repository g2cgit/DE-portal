import copy
import json
import runpy
import uuid
from pathlib import Path

import pytest

from src.car_loader import LOOKUPS, REQUIRED_TEXT_FIELDS, prepare_car


@pytest.fixture
def car_record():
    return {
        "ID": str(uuid.uuid4()), "asset_type": "Car", "source_name": "Bonhams", "sale_id": "car-sale-test",
        "sale_date": "2026-11-03", "sale_title": "Test sale", "sale_url": " https://example.test/unrelated-sale-slug ",
        "location": "London", "asset_number": "0012", "description_block": " Original description ",
        "image_url": "https://example.test/car.jpg", "asset_url": "https://example.test/car", "data_source": "auction",
        "manufacturer": "Ferrari", "model": "911 Carrera RS", "coach_builder": "Test coachbuilder",
        "engine_type": "Flat-six", "transmission_type": "Manual", "body_style": "Coupe", "plate_type": None,
        "color_exterior": "Red", "color_interior": "Black", "condition_exterior": "Good",
        "condition_interior": None, "condition_mechanical": None, "wheel_type": "Alloy", "wheel_material": "Aluminium",
        "tire_brand": None, "tire_type": "Road", "year_of_manufacture": " 1973 ", "chassis_number": "0000123",
        "engine_number": " Engine-001 ", "body_number": None, "engine_displacement": "3.0 L", "drivetrain": None,
        "suspension": None, "brake": None, "wheel_size": "15 in", "tire_size": "185/70 R15",
        **{field: "Source text" for field in REQUIRED_TEXT_FIELDS}, "mileage": "45,000 km",
        "restoration_history": "Restored by Porsche Classic", "matching_numbers": True, "spare_wheel": False,
        "asset_price": [{"pricing_type": "low estimate", "currency": "GBP", "effective_date": "2026-11-03", "amount": 100, "amount_usd": 120},
                        {"pricing_type": "high estimate", "currency": "GBP", "effective_date": "2026-11-03", "amount": 200, "amount_usd": 240}],
    }


def test_car_process_preserves_source_semantics_and_types(car_record):
    before = copy.deepcopy(car_record)
    normalized, values = prepare_car(car_record)
    assert normalized["data_source"] == "Auction"
    assert values["manufacturer"] == "Ferrari" and values["model"] == "911 Carrera RS"
    assert values["year_of_manufacture"] == 1973
    assert values["chassis_number"] == "0000123"
    assert values["restoration_history"] == "Restored by Porsche Classic"
    assert values["engine_displacement"] == "3.0 L" and values["mileage"] == "45,000 km"
    assert values["engine_number"] == " Engine-001 "
    assert values["spare_wheel"] is False
    assert car_record == before


@pytest.mark.parametrize("field,value", [("matching_numbers", "true"), ("spare_wheel", 0), ("matching_numbers", None),
    ("manufacturer", None), ("coach_builder", ""), ("year_of_manufacture", "1973.5"), ("year_of_manufacture", "1973.0"),
    ("year_of_manufacture", True), ("year_of_manufacture", str(2**63)), ("model", "a"*256), ("provenance", None)])
def test_invalid_values_rejected_without_coercion(car_record, field, value):
    car_record[field] = value
    with pytest.raises(ValueError):
        prepare_car(car_record)


@pytest.mark.parametrize("table", ["CarBody", "CarCondition", "CarTire"])
def test_empty_required_lookup_group_is_not_replaced_with_placeholder(car_record, table):
    for field in LOOKUPS[table][1]:
        car_record[field] = None
    with pytest.raises(ValueError, match="no placeholder"):
        prepare_car(car_record)


def test_car_mapping_has_all_process_rows_and_no_legacy_paths():
    root = Path(__file__).resolve().parents[1]
    rules = json.loads((root / "config/sot_feature_rules/car.json").read_text())
    assert rules["process_workbook"] == "carprocess.xlsx" and rules["process_sheet"] == "CarV2"
    assert rules["mapping_count"] == 100
    assert {row["source_row"] for row in rules["mappings"]} == set(range(2, 102))
    assert not {"AuctionLot", "AuctionSale", "LotProcessing", "AuctionHouse"} & {m["db_table"] for m in rules["mappings"]}
    assert rules["features"]["year_of_manufacture"]["db_data_type"] == "bigint"
    assert "asset_price" not in rules["features"]
    assert rules["features"]["data_source"]["db_table"] == "DataSource"


def test_car_rule_regeneration_matches_committed_workbook_mappings():
    root = Path(__file__).resolve().parents[1]
    workbook = Path.home() / "Downloads/carprocess.xlsx"
    if not workbook.exists():
        pytest.skip("CarV2 reference workbook unavailable")
    build = runpy.run_path(str(root / "scripts/align_car_process_rules.py"))["build_car_rules"]
    committed = json.loads((root / "config/sot_feature_rules/car.json").read_text())
    assert build(workbook, root / "verified-barkr-database.sql") == committed
