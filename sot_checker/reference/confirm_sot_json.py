#!/usr/bin/env python3
"""Check one JSON file against its SOT and PostgreSQL schemas."""

from pathlib import Path

from loader import verify_sot_json


# Set these paths before running this script.
# The standardized JSON that will eventually be loaded into the database.
input_json_path = "Data_Load/GPU/sot_adjusted_gpu_remapped_snapshot_scraping.json"
# Where to save the SOT and DB compatibility report.
output_json_path = "Data_Load/GPU/sot_adjusted_gpu_report_snapshot_scraping.json"
# PostgreSQL schema used for DB value restrictions.
database_schema_path = "SOT_Guidelines/barkr-unified-db-dev.sql"


def main() -> int:
    if not input_json_path.strip():
        print("Configuration error: input_json_path must be set")
        return 2
    if not output_json_path.strip():
        print("Configuration error: output_json_path must be set")
        return 2
    if not database_schema_path.strip():
        print("Configuration error: database_schema_path must be set")
        return 2

    issues = verify_sot_json(
        input_json_path,
        output_json_path,
        database_schema=database_schema_path,
    )
    print(f"Wrote {len(issues)} issue(s) to {Path(output_json_path)}")
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
