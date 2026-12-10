import logging
import json
import re
from pathlib import Path

import pytest

from src.schema_initializer import SchemaInitializationError, _missing_table_ddl, ensure_barkr_schema
from src.schema_manifest import ALL_BARKR_TABLES


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DDL = (PROJECT_ROOT / "verified-barkr-database.sql").read_text(encoding="utf-8")
DUMP_TABLES = tuple(re.findall(r'CREATE TABLE public\."([^"]+)"', DDL))
MANIFEST_ONLY_TABLES = set(ALL_BARKR_TABLES) - set(DUMP_TABLES)


def test_partial_schema_preserves_existing_tables_and_creates_complete_missing_definitions():
    sql = _missing_table_ddl(DDL, {"Artist", "ArtworkFeatures"}, DUMP_TABLES)

    assert 'CREATE TABLE public."Artist"' not in sql
    assert 'ALTER TABLE ONLY public."Artist"' not in sql
    assert 'CREATE TABLE public."ArtworkFeatures"' not in sql
    assert 'ALTER TABLE ONLY public."ArtworkFeatures"' not in sql
    assert 'CREATE TABLE public."ArtworkMaterial"' in sql
    assert 'ALTER TABLE public."ArtworkMaterial" ALTER COLUMN material_id ADD GENERATED' in sql
    assert 'ADD CONSTRAINT "ArtworkMaterial_pkey"' in sql
    assert 'REFERENCES public."ArtworkMedium"' in sql
    assert sql.index('CREATE TABLE public."ArtworkMedium"') < sql.index('REFERENCES public."ArtworkMedium"')


def test_empty_schema_keeps_all_dump_table_and_alter_statements():
    sql = _missing_table_ddl(DDL, set(), DUMP_TABLES)
    assert re.findall(r'^(?:CREATE|ALTER) TABLE[^\n]*', sql, re.MULTILINE) == re.findall(
        r'^(?:CREATE|ALTER) TABLE[^\n]*', DDL, re.MULTILINE
    )


def test_unknown_required_table_blocks_ddl():
    with pytest.raises(SchemaInitializationError, match="MissingTable"):
        _missing_table_ddl(DDL, {"Artist"}, ("Artist", "MissingTable"))


def test_manifest_dump_mismatch_is_reported_before_any_writes(tmp_path):
    (tmp_path / "verified-barkr-database.sql").write_text(DDL, encoding="utf-8")
    conn = Connection({"Artist"})
    with pytest.raises(SchemaInitializationError) as excinfo:
        ensure_barkr_schema(conn, tmp_path, (*ALL_BARKR_TABLES, "MissingTable"), logging.getLogger(__name__))
    assert "MissingTable" in str(excinfo.value)
    assert conn.writes == []


def test_authoritative_schema_covers_complete_manifest():
    assert not MANIFEST_ONLY_TABLES
    assert (PROJECT_ROOT / "sql" / "schema.sql").read_text(encoding="utf-8") == DDL


def test_all_artwork_workbook_columns_have_schema_destinations():
    rules = json.loads((PROJECT_ROOT / "config/sot_feature_rules/artwork.json").read_text(encoding="utf-8"))
    assert rules["process_workbook"] == "Artwork Process (1).xlsx"
    assert rules["process_sheet"] == "ArtworkV2"
    assert len(rules["mappings"]) == rules["mapping_count"] == 71
    assert {mapping["process_source_row"] for mapping in rules["mappings"]} == set(range(2, 73))
    for mapping in rules["mappings"]:
        table = re.search(rf'CREATE TABLE public\."{mapping["db_table"]}" \((.*?)\n\);', DDL, re.S)
        assert table, mapping["db_table"]
        assert re.search(rf'^\s+{mapping["db_column"]}\s', table[1], re.M), mapping
    assert {"source_name", "sale_title", "sale_url", "asset_number", "asset_url", "data_source", "creation_year_end"}.issubset(rules["features"])


def test_unrecognized_dump_object_is_rejected():
    with pytest.raises(SchemaInitializationError, match="Unsupported"):
        _missing_table_ddl(DDL + '\n-- TOC entry 999\nDROP TABLE public."Artist";', {"Artist"}, ())


class Connection:
    def __init__(self, tables, fail=False, create=True):
        self.tables = set(tables)
        self.fail = fail
        self.create = create
        self.writes = []
        self.rolled_back = False

    def __enter__(self):
        self.before = self.tables.copy()
        return self

    def __exit__(self, exc_type, *_args):
        if exc_type:
            self.tables = self.before
            self.rolled_back = True
        return False

    def cursor(self):
        return Cursor(self)


class Cursor:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, sql):
        self.column_query = "FROM information_schema.columns" in sql
        if self.column_query:
            return
        if "FROM information_schema.tables" in sql:
            return
        self.conn.writes.append(sql)
        new = set(re.findall(r'CREATE TABLE public\."([^"]+)"', sql))
        assert not new & self.conn.tables, "Existing table would be recreated"
        if self.conn.create:
            self.conn.tables.update(new)
        if self.conn.fail:
            raise RuntimeError("foreign key dependency incompatible")

    def fetchall(self):
        if getattr(self, "column_query", False):
            return []
        return [(table,) for table in self.conn.tables]


def test_partial_initialization_succeeds_and_second_run_performs_no_writes():
    conn = Connection({"Artist"} | MANIFEST_ONLY_TABLES)
    status = ensure_barkr_schema(conn, PROJECT_ROOT, ALL_BARKR_TABLES, logging.getLogger(__name__))
    assert status.initialized
    assert status.coverage.is_ready
    assert not ensure_barkr_schema(conn, PROJECT_ROOT, ALL_BARKR_TABLES, logging.getLogger(__name__)).initialized
    assert len(conn.writes) == 1


@pytest.mark.parametrize("fail,create,error", [(True, True, RuntimeError), (False, False, SchemaInitializationError)])
def test_failed_execution_or_incomplete_coverage_rolls_back(fail, create, error):
    before = {"Artist"} | MANIFEST_ONLY_TABLES
    conn = Connection(before, fail=fail, create=create)
    with pytest.raises(error):
        ensure_barkr_schema(conn, PROJECT_ROOT, ALL_BARKR_TABLES, logging.getLogger(__name__))
    assert conn.rolled_back
    assert conn.tables == before
