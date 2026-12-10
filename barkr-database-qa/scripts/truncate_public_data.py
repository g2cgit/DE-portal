from __future__ import annotations

import argparse
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from src.database import connect, load_config  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Preview or remove all rows from every table in the configured public schema."
    )
    parser.add_argument("--database", required=True, help="Exact database name required as a safety check.")
    parser.add_argument("--execute", action="store_true", help="Perform TRUNCATE; otherwise preview only.")
    args = parser.parse_args()

    config = load_config(PROJECT_ROOT)
    if args.database != config.dbname:
        parser.error(f"Configured database is {config.dbname!r}, not {args.database!r}.")

    conn = connect(config)
    try:
        from psycopg2 import sql

        with conn.cursor() as cur:
            cur.execute("SELECT current_database(), current_user, current_schema(), version()")
            database, user, schema, version = cur.fetchone()
            if database != args.database or schema != "public":
                raise RuntimeError(
                    f"Safety check failed: connected database/schema is {database!r}/{schema!r}."
                )

            cur.execute(
                "SELECT tablename FROM pg_tables "
                "WHERE schemaname = 'public' ORDER BY tablename"
            )
            tables = [row[0] for row in cur.fetchall()]
            row_counts = []
            for table in tables:
                cur.execute(
                    sql.SQL("SELECT count(*) FROM {}").format(
                        sql.Identifier("public", table)
                    )
                )
                row_counts.append((table, cur.fetchone()[0]))

            nonempty = [(table, count) for table, count in row_counts if count]
            total_rows = sum(count for _, count in row_counts)
            print(f"Database: {database}")
            print(f"User: {user}")
            print(f"Schema: {schema}")
            print(f"PostgreSQL: {version.split(',')[0]}")
            print(f"Tables: {len(tables)}")
            print(f"Non-empty tables: {len(nonempty)}")
            print(f"Rows before: {total_rows}")
            for table, count in nonempty:
                print(f"  {table}: {count}")

            if not args.execute:
                print("Preview only: no data was changed.")
                conn.rollback()
                return 0

            if tables:
                identifiers = [sql.Identifier("public", table) for table in tables]
                cur.execute(
                    sql.SQL("TRUNCATE TABLE {} RESTART IDENTITY CASCADE").format(
                        sql.SQL(", ").join(identifiers)
                    )
                )
            conn.commit()

            remaining_rows = 0
            for table in tables:
                cur.execute(
                    sql.SQL("SELECT count(*) FROM {}").format(
                        sql.Identifier("public", table)
                    )
                )
                remaining_rows += cur.fetchone()[0]
            print(f"Rows after: {remaining_rows}")
            print("Completed: table definitions were preserved and identity sequences were reset.")
        return 0
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
