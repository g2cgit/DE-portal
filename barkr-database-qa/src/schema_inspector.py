from dataclasses import dataclass, field


QA_TABLES = {"qa_runs", "qa_results"}


@dataclass
class ColumnInfo:
    name: str
    data_type: str
    nullable: bool
    max_length: int | None = None


@dataclass
class ForeignKeyInfo:
    column: str
    references_table: str
    references_column: str


@dataclass
class TableInfo:
    name: str
    columns: dict[str, ColumnInfo] = field(default_factory=dict)
    primary_keys: list[str] = field(default_factory=list)
    foreign_keys: list[ForeignKeyInfo] = field(default_factory=list)
    unique_constraints: list[list[str]] = field(default_factory=list)
    row_count: int = 0


def inspect_schema(conn, include_qa_tables: bool = False) -> dict[str, TableInfo]:
    tables = _get_tables(conn, include_qa_tables)
    for table in tables.values():
        table.columns = _get_columns(conn, table.name)
        table.primary_keys = _get_primary_keys(conn, table.name)
        table.foreign_keys = _get_foreign_keys(conn, table.name)
        table.unique_constraints = _get_unique_constraints(conn, table.name)
        table.row_count = _get_row_count(conn, table.name)
    return tables


def _get_tables(conn, include_qa_tables: bool) -> dict[str, TableInfo]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
            ORDER BY table_name
            """
        )
        names = [row[0] for row in cur.fetchall()]
    if not include_qa_tables:
        names = [name for name in names if name not in QA_TABLES]
    return {name: TableInfo(name=name) for name in names}


def _get_columns(conn, table_name: str) -> dict[str, ColumnInfo]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT column_name, data_type, is_nullable, character_maximum_length
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = %s
            ORDER BY ordinal_position
            """,
            (table_name,),
        )
        return {
            name: ColumnInfo(name=name, data_type=data_type, nullable=is_nullable == "YES", max_length=max_length)
            for name, data_type, is_nullable, max_length in cur.fetchall()
        }


def _get_primary_keys(conn, table_name: str) -> list[str]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT kcu.column_name
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
              ON tc.constraint_name = kcu.constraint_name
             AND tc.table_schema = kcu.table_schema
            WHERE tc.table_schema = 'public'
              AND tc.table_name = %s
              AND tc.constraint_type = 'PRIMARY KEY'
            ORDER BY kcu.ordinal_position
            """,
            (table_name,),
        )
        return [row[0] for row in cur.fetchall()]


def _get_foreign_keys(conn, table_name: str) -> list[ForeignKeyInfo]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT kcu.column_name, ccu.table_name, ccu.column_name
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
              ON tc.constraint_name = kcu.constraint_name
             AND tc.table_schema = kcu.table_schema
            JOIN information_schema.constraint_column_usage ccu
              ON ccu.constraint_name = tc.constraint_name
             AND ccu.table_schema = tc.table_schema
            WHERE tc.table_schema = 'public'
              AND tc.table_name = %s
              AND tc.constraint_type = 'FOREIGN KEY'
            ORDER BY kcu.column_name
            """,
            (table_name,),
        )
        return [ForeignKeyInfo(column, ref_table, ref_column) for column, ref_table, ref_column in cur.fetchall()]


def _get_unique_constraints(conn, table_name: str) -> list[list[str]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT tc.constraint_name, kcu.column_name
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
              ON tc.constraint_name = kcu.constraint_name
             AND tc.table_schema = kcu.table_schema
            WHERE tc.table_schema = 'public'
              AND tc.table_name = %s
              AND tc.constraint_type IN ('PRIMARY KEY', 'UNIQUE')
            ORDER BY tc.constraint_name, kcu.ordinal_position
            """,
            (table_name,),
        )
        grouped: dict[str, list[str]] = {}
        for constraint_name, column_name in cur.fetchall():
            grouped.setdefault(constraint_name, []).append(column_name)
        return list(grouped.values())


def _get_row_count(conn, table_name: str) -> int:
    from psycopg2 import sql

    with conn.cursor() as cur:
        cur.execute(sql.SQL("SELECT COUNT(*) FROM {}").format(sql.Identifier(table_name)))
        return int(cur.fetchone()[0])
