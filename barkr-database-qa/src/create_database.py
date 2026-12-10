from __future__ import annotations

import argparse
import sys
from pathlib import Path

import psycopg2
from psycopg2 import sql

ROOT = Path(__file__).resolve().parents[1]
if __package__ is None or __package__ == "":
    sys.path.insert(0, str(ROOT))

from src.database import connect, load_config

SCHEMA = ROOT / "sql" / "schema.sql"


def create_database_and_schema() -> None:
    config = load_config(ROOT)
    maintenance = psycopg2.connect(
        host=config.host, port=config.port, dbname="postgres",
        user=config.user, password=config.password,
    )
    maintenance.autocommit = True
    try:
        with maintenance.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (config.dbname,))
            if cur.fetchone() is None:
                cur.execute(sql.SQL("CREATE DATABASE {} ENCODING 'UTF8'").format(sql.Identifier(config.dbname)))
                print(f"Created database: {config.dbname}")
            else:
                print(f"Database already exists: {config.dbname}")
    finally:
        maintenance.close()

    conn = connect(config)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE'")
            if cur.fetchone()[0]:
                print("Public tables already exist; leaving the existing schema untouched.")
                return
            cur.execute(SCHEMA.read_text(encoding="utf-8"))
        conn.commit()
        print(f"Schema applied from {SCHEMA.name}.")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def main() -> int:
    argparse.ArgumentParser(description="Create the local Barkr PostgreSQL database and apply the verified schema.").parse_args()
    try:
        create_database_and_schema()
    except Exception as exc:
        print(f"ERROR: Could not create/apply the Barkr database: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
