from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from psycopg2.extras import Json

ROOT = Path(__file__).resolve().parents[1]
if __package__ is None or __package__ == "":
    sys.path.insert(0, str(ROOT))

from src.database import connect, load_config

DEFAULT_DATA = ROOT / "data" / "barkr_qa_dummy_data.json"


def _cases(path: Path) -> list[dict[str, Any]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    cases = payload.get("qa_test_cases") if isinstance(payload, dict) else None
    if not isinstance(cases, list) or not all(isinstance(case, dict) for case in cases):
        raise ValueError("Expected a top-level qa_test_cases array of JSON objects.")
    return cases


def load_cases(path: Path) -> int:
    cases = _cases(path)
    config = load_config(ROOT)
    conn = connect(config)
    try:
        with conn.cursor() as cur:
            cur.execute("CREATE SCHEMA IF NOT EXISTS qa_sandbox")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS qa_sandbox.test_cases (
                    case_id TEXT PRIMARY KEY,
                    case_type TEXT NOT NULL,
                    description TEXT,
                    payload JSONB NOT NULL,
                    loaded_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
            """)
            for index, case in enumerate(cases, start=1):
                case_id = str(case.get("case_id") or case.get("id") or f"case-{index}")
                case_type = str(case.get("type") or case.get("case_type") or "unspecified")
                cur.execute("""
                    INSERT INTO qa_sandbox.test_cases(case_id, case_type, description, payload)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (case_id) DO UPDATE SET
                        case_type = EXCLUDED.case_type,
                        description = EXCLUDED.description,
                        payload = EXCLUDED.payload,
                        loaded_at = now()
                """, (case_id, case_type, case.get("description"), Json(case)))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return len(cases)


def main() -> int:
    parser = argparse.ArgumentParser(description="Load QA case definitions into an isolated PostgreSQL sandbox table.")
    parser.add_argument("json_file", nargs="?", type=Path, default=DEFAULT_DATA)
    args = parser.parse_args()
    try:
        count = load_cases(args.json_file)
    except Exception as exc:
        print(f"ERROR: {exc}")
        return 1
    print(f"Loaded {count} QA test case definition(s) to qa_sandbox.test_cases.")
    print("These definitions are isolated from Barkr asset tables.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
