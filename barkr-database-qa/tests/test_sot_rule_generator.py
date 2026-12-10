import runpy
from pathlib import Path


GENERATOR = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "scripts" / "generate_sot_feature_rules_from_excel.py")
)
merge_process_rules = GENERATOR["merge_process_rules"]
allows_null_from_process = GENERATOR["allows_null_from_process"]


def test_null_if_permitted_is_recognized_as_nullable_process_language():
    assert allows_null_from_process(
        "Cast to string, trim whitespace, preserve Unicode; NULL if permitted."
    )


def test_card_sale_id_explicit_nullability_override_survives_rule_generation():
    payload = {
        "asset_type": "Card",
        "features": {
            "sale_id": {
                "nullable": False,
                "rules": ["required_key", "required_value", "source_fidelity", "string"],
            }
        },
    }
    process_payload = {
        "source_workbook": "card process.xlsx",
        "source_sheet": "Card",
        "mappings": [
            {
                "json_key": "sale_id",
                "db_table": "AuctionSale",
                "db_column": "json_sale_id",
                "db_column_normalized": "json_sale_id",
                "db_data_type": "character varying(255)",
                "definition": "Trim string; validate <=255; load external/source sale identifier.",
                "source_row": 11,
            }
        ],
    }

    merged = merge_process_rules(
        payload,
        process_payload,
        {("AuctionSale", "json_sale_id"): False},
    )
    sale_id = merged["features"]["sale_id"]

    assert sale_id["nullable"] is True
    assert sale_id["missing_value"] == {"allowed": False, "representation": "null"}
    assert "required_key" in sale_id["rules"]
    assert "required_value" not in sale_id["rules"]
    assert sale_id["db_nullable"] is False


def test_watch_string_nullability_overrides_cover_all_observed_null_fields():
    nullable_fields = {
        "band_material",
        "brand",
        "case_material",
        "dial_color",
        "gold_type",
        "model",
    }

    for feature_key in nullable_fields:
        payload = {
            "asset_type": "Watch",
            "features": {
                feature_key: {
                    "nullable": False,
                    "rules": ["required_key", "required_value", "source_fidelity", "string"],
                }
            },
        }
        process_payload = {
            "source_workbook": "Watch process.xlsx",
            "source_sheet": "Watch",
            "mappings": [
                {
                    "json_key": feature_key,
                    "db_table": "WatchLookup",
                    "db_column": feature_key,
                    "db_column_normalized": feature_key,
                    "db_data_type": "character varying(255)",
                    "definition": "Reject missing/blank value because the DB column is NOT NULL.",
                    "source_row": 1,
                }
            ],
        }

        merged = merge_process_rules(
            payload,
            process_payload,
            {("WatchLookup", feature_key): False},
        )
        feature = merged["features"][feature_key]

        assert feature["nullable"] is True
        assert feature["missing_value"] == {"allowed": False, "representation": "null"}
        assert "required_key" in feature["rules"]
        assert "required_value" not in feature["rules"]
        assert feature["db_nullable"] is False


def test_process_only_fields_are_added_and_requiredness_uses_process_and_schema():
    payload = {"asset_type": "Jet", "features": {}}
    process_payload = {
        "source_workbook": "jet process.xlsx",
        "source_sheet": "Jet",
        "mappings": [
            {
                "json_key": "sale_id",
                "json_key_normalized": "sale_id",
                "json_data_type": "string",
                "data_type": "string",
                "db_table": "AuctionSale",
                "db_column": "json_sale_id",
                "db_column_normalized": "json_sale_id",
                "db_data_type": "character varying(255)",
                "definition": "Require string; reject absent/null.",
                "rules": ["source_fidelity", "trimmed"],
                "source_row": 11,
            },
            {
                "json_key": "serial_number",
                "json_key_normalized": "serial_number",
                "json_data_type": "string",
                "data_type": "string",
                "db_table": "JetFeatures",
                "db_column": "serial_number",
                "db_column_normalized": "serial_number",
                "db_data_type": "character varying(255)",
                "definition": "Load SQL NULL if absent/null.",
                "rules": ["source_fidelity", "trimmed"],
                "source_row": 61,
            },
        ],
    }

    merged = merge_process_rules(
        payload,
        process_payload,
        {("AuctionSale", "json_sale_id"): False, ("JetFeatures", "serial_number"): True},
    )

    assert merged["feature_count"] == 2
    assert merged["features"]["sale_id"]["missing_value"]["allowed"] is False
    assert merged["features"]["sale_id"]["nullable"] is True
    assert "required" not in merged["mappings"][0]["rules"]
    assert merged["features"]["serial_number"]["missing_value"]["allowed"] is True
    assert "required" not in merged["mappings"][1]["rules"]
