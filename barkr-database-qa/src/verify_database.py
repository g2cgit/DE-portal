from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __package__ is None or __package__ == "":
    sys.path.insert(0, str(ROOT))

from psycopg2 import sql

from src.database import connect, load_config
from src.schema_manifest import ALL_BARKR_TABLES


def verify() -> int:
    conn = connect(load_config(ROOT))
    failures = 0
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database(), current_user")
            dbname, user = cur.fetchone()
            print(f"Connected to {dbname} as {user}.")
            cur.execute("""SELECT table_name FROM information_schema.tables
                           WHERE table_schema = 'public' AND table_type = 'BASE TABLE'""")
            existing = {row[0] for row in cur.fetchall()}
            expected = set(ALL_BARKR_TABLES)
            missing = sorted(expected - existing)
            if missing:
                failures += 1
                print("Missing expected tables: " + ", ".join(missing))
            print(f"{'TABLE':38} ROWS")
            print("-" * 50)
            for table in sorted(existing & expected):
                cur.execute(sql.SQL("SELECT count(*) FROM public.{}").format(sql.Identifier(table)))
                print(f"{table:38} {cur.fetchone()[0]}")
            cur.execute("""SELECT count(*) FROM pg_constraint c
                           JOIN pg_namespace n ON n.oid = c.connamespace
                           WHERE n.nspname = 'public' AND c.contype = 'f' AND NOT c.convalidated""")
            unvalidated = cur.fetchone()[0]
            if unvalidated:
                failures += 1
                print(f"Unvalidated foreign-key constraints: {unvalidated}")
            cur.execute("""SELECT count(*) FROM (
                           SELECT json_id FROM public."LotProcessing"
                           WHERE json_id IS NOT NULL GROUP BY json_id HAVING count(*) > 1
                           ) duplicates""")
            duplicate_ids = cur.fetchone()[0]
            if duplicate_ids:
                failures += 1
                print(f"Duplicate LotProcessing.json_id values: {duplicate_ids}")
            else:
                print("Seed ID duplicate check: PASS")
        return 1 if failures else 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(verify())
