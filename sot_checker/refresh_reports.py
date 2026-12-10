"""Refresh explanations in a completed run's CSVs without running validation or DB QA."""
from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import sys
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[1]
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

from sot_checker.checker import GUIDELINES_DIR, _hash
from sot_checker.loader import sot_schema_verifier as verifier
from sot_checker.loader.source_policy import POLICY_PATH, load_source_policy
from sot_checker.reporting import DETAIL_FIELDS, SUMMARY_FIELDS, FailureSummary, MISSING, csv_row, describe_finding, summary_csv_row, value_at, write_csv


def refresh(run_directory):
    run = Path(run_directory).resolve()
    state = json.loads((run / "run.json").read_text(encoding="utf-8"))
    if state.get("status") not in {"FAILED", "PASSED", "WARNING", "CANCELLED"}:
        raise ValueError("Only a completed run's reports can be refreshed.")
    sources = list((run / "input").glob("*"))
    if len(sources) != 1 or not sources[0].is_file():
        raise ValueError("Expected exactly one retained input JSON.")
    source = sources[0]
    if not state.get("fileSha256") or _hash(source) != state["fileSha256"]:
        raise ValueError("Retained input does not match the original run fingerprint.")
    artifacts = run / "artifacts"
    with (artifacts / "sot_report.json").open(encoding="utf-8") as handle:
        prefix = handle.read(32768).split('"issues":', 1)[0].rstrip().rstrip(',')
    metadata = json.loads(prefix + "\n}")
    source_policy = None
    if metadata.get("source_policy_sha256"):
        if _hash(POLICY_PATH) != metadata["source_policy_sha256"]:
            raise ValueError("Source policy changed since this run. Preserve historical rules when refreshing reports.")
        source_policy = load_source_policy()
    for name, expected in metadata.get("rules_sha256", {}).items():
        if _hash(GUIDELINES_DIR / name) != expected:
            raise ValueError(f"SOT guide changed since this run: {name}. Preserve historical rules when refreshing reports.")
    with source.open(encoding="utf-8-sig") as handle:
        payload = json.load(handle)
    records = payload if isinstance(payload, list) else [payload]
    schemas = verifier._load_schemas()
    destination = artifacts / "sot_findings.csv"
    backup_dir = run / "report_backups"
    backup_dir.mkdir(exist_ok=True)
    backup = backup_dir / "sot_findings.original.csv"
    if not backup.exists():
        shutil.copy2(destination, backup)
    temp = destination.with_suffix(".csv.tmp")
    summary = FailureSummary()
    count = 0
    csv.field_size_limit(50_000_000)

    def explained_rows():
        nonlocal count
        with backup.open(encoding="utf-8-sig", newline="") as handle:
            for old in csv.DictReader(handle):
                count += 1
                index = int(old["record_index"]) if old.get("record_index", "").isdigit() else None
                record = records[index] if index is not None and index < len(records) and isinstance(records[index], dict) else {}
                field = old["column_name"]
                native_key = re.sub(r"\[\d+\]\.([^.[\]]+)", r"[\1]", field)
                row = {**old, "record_index": index, "actual_value": None}
                actual = value_at(record, field)
                row["actual_value"] = None if actual is MISSING else actual
                guide = schemas.get(str(record.get("asset_type", "")).casefold())
                row.update(describe_finding(field, native_key, old["message"], record, guide, Path(metadata.get("database_schema", "PostgreSQL schema")).name, source_policy))
                summary.add(row)
                yield csv_row(row)

    try:
        write_csv(temp, explained_rows(), DETAIL_FIELDS)
        expected_count = state.get("counts", {}).get("failed")
        if expected_count is not None and count != expected_count:
            raise ValueError(f"Finding count changed: {count} vs original {expected_count}.")
        groups = summary.rows()
        summary_path = artifacts / "sot_failure_summary.csv"
        summary_temp = summary_path.with_suffix(".csv.tmp")
        write_csv(summary_temp, (summary_csv_row(row) for row in groups), SUMMARY_FIELDS)
        temp.replace(destination)
        summary_temp.replace(summary_path)
    finally:
        if temp.exists():
            temp.unlink()
    return {"run_id": state["id"], "findings": count, "failure_groups": len(groups),
            "detailed_report": str(destination), "summary_report": str(summary_path), "original_backup": str(backup)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_directory", type=Path)
    args = parser.parse_args()
    print(json.dumps(refresh(args.run_directory), indent=2))
