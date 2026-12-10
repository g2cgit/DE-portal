import pytest

from src import db_verifier


def fields(medium_status="PASS"):
    return [
        {"check_category": "FOREIGN_KEY_RESOLUTION", "status": "PASS", "referenced_table": "ArtworkMaterial",
         "resolved_column": "material", "resolved_value": "pigment print"},
        {"check_category": "FOREIGN_KEY_RESOLUTION", "status": medium_status,
         "source_table": "ArtworkMaterial", "source_column": "medium_id", "referenced_table": "ArtworkMedium",
         "resolved_column": "medium", "resolved_value": "photographs", "foreign_key_value": 2},
    ]


def run(monkeypatch, stored, medium_status="PASS"):
    calls = []
    def select(_conn, query, params):
        calls.append((query, params))
        count = sum(row == params for row in stored)
        return ([{"duplicate_count": count}] if count else []), None
    monkeypatch.setattr(db_verifier, "_run_select", select)
    rows = db_verifier._verify_lookup_duplicates(None, "run", "sample.json", 1, {"ID": "sample"}, "artwork",
        fields(medium_status), {}, {"ArtworkMaterial": "ArtworkMaterial"}, {"ArtworkMaterial": {"material", "medium_id"}})
    return rows, calls


def test_same_material_different_medium_is_not_duplicate(monkeypatch):
    rows, calls = run(monkeypatch, [("pigment print", 2), ("pigment print", 3)])
    assert rows[0]["status"] == "PASS"
    assert rows[0]["actual_value"] == 1
    assert rows[0]["column"] == "material,medium_id"
    query, params = calls[0]
    assert params == ("pigment print", 2)
    assert '"medium_id" IS NOT DISTINCT FROM %s' in query
    assert 'GROUP BY "material", "medium_id"' in query


def test_same_material_same_medium_is_still_duplicate(monkeypatch):
    rows, _ = run(monkeypatch, [("pigment print", 2), ("pigment print", 2)])
    assert rows[0]["status"] == "DUPLICATE"
    assert rows[0]["actual_value"] == 2


@pytest.mark.parametrize("medium_status", ["QUERY_ERROR", "MISSING_RECORD", "ORPHAN_FOREIGN_KEY"])
def test_failed_medium_resolution_does_not_produce_a_false_pass(monkeypatch, medium_status):
    rows, calls = run(monkeypatch, [("pigment print", 2)], medium_status)
    assert rows == []
    assert calls == []
