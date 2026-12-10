from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __package__ is None or __package__ == "":
    sys.path.insert(0, str(ROOT))

from src.database import connect, load_config
from src.input_validator import InputValidationError, load_and_validate_input_file
from src.local_loader import _load_record, _record_existed

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA = ROOT / "data" / "barkr_qa_dummy_data.json"


def load_file(path: Path) -> tuple[int, int]:
    batch = load_and_validate_input_file(path)
    config = load_config(ROOT)
    conn = connect(config)
    inserted = reused = 0
    try:
        # A single transaction makes a seed file all-or-nothing.
        for index, record in enumerate(batch.records, start=1):
            try:
                existed = _record_existed(conn, record["ID"])
                _load_record(conn, record)
                reused += int(existed)
                inserted += int(not existed)
            except Exception as exc:
                raise RuntimeError(f"Record {index} (ID={record.get('ID')!r}) failed: {exc}") from exc
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return inserted, reused


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate and load Barkr JSON records into PostgreSQL.")
    parser.add_argument("json_file", nargs="?", type=Path, default=DEFAULT_DATA)
    args = parser.parse_args()
    try:
        inserted, reused = load_file(args.json_file)
    except Exception as exc:
        print(f"ERROR: {exc}")
        return 1
    print("Database connected successfully.")
    print(f"Records inserted: {inserted}")
    print(f"Records updated/reused: {reused}")
    print("Database seeding completed successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
