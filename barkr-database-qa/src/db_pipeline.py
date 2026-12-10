from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import shutil
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .database import connect, load_config
from .db_verifier import FAILURE_STATUSES, _resolve_table_names, discover_cloud_records, verify_batches
from .input_validator import InputBatch, InputValidationError, discover_input_files, load_and_validate_input_file
from .local_loader import load_batches
from .local_test_schema import LOCAL_TEST_SCHEMA_WARNING, ensure_local_test_schema
from .logger import setup_logger
from .notification import write_notification_summary
from .schema_initializer import SchemaInitializationError, authoritative_ddl_path, ensure_barkr_schema
from .schema_manifest import EXPECTED_TABLE_COUNT, normalize_asset_type, required_tables_for_asset_types, validate_manifest
from .verified_report import write_verified_report
from .report_status import normalize_report_statuses
from .verified_report_docx import write_verified_report_docx
from .source_selection import print_source_inventory, select_source_batches, record_source_name, source_label, select_balanced_asset_batches
from .asset_report_groups import group_database_report_files


PROJECT_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = PROJECT_ROOT.parent
INPUT_DIR = PROJECT_ROOT / "input"
CHECK_DIR = PROJECT_ROOT / "check"
REPORT_DIR = PROJECT_ROOT / "reports"
LOG_DIR = PROJECT_ROOT / "logs"
NOTIFICATION_DIR = PROJECT_ROOT / "notifications"
INPUT_HISTORY_DIR = PROJECT_ROOT / "pipeline_seed_input"
IST = timezone(timedelta(hours=5, minutes=30), name="IST")


@dataclass(frozen=True)
class PipelineOptions:
    mode: str
    input_dir: Path = INPUT_DIR
    dry_run: bool = False
    qa_source: str = "local"
    asset_types: tuple[str, ...] = ()
    check_dir: Path = CHECK_DIR
    listing_limit: int | None = None
    input_files: tuple[Path, ...] = ()
    select_by_source: bool = False
    per_source_limit: int | None = None
    prompt_source_limits: bool = False
    balanced_sample: bool = False

    def __post_init__(self):
        if self.balanced_sample:
            if self.qa_source != "google-cloud":
                raise ValueError("Balanced sampling is only supported for Database QA.")
            if self.listing_limit is not None or self.select_by_source or self.prompt_source_limits or self.per_source_limit is not None:
                raise ValueError("Balanced sampling cannot be combined with other listing limits.")
        if self.listing_limit is not None and self.listing_limit <= 0:
            raise ValueError("Listing limit must be positive or None for all listings.")
        if self.input_files and self.qa_source != "local":
            raise ValueError("Input file selection is only supported for local Input JSON QA.")
        if self.select_by_source or self.prompt_source_limits or self.per_source_limit is not None:
            if self.qa_source != "local":
                raise ValueError("Per-source selection is only supported for local Input JSON QA.")
            if self.listing_limit is not None:
                raise ValueError("Choose a total listing limit or per-source limits, not both.")
        if self.per_source_limit is not None and self.per_source_limit < 0:
            raise ValueError("Per-source listing limit must be non-negative or None for all.")


def run_db_qa_pipeline(options: PipelineOptions) -> int:
    logger = setup_logger(LOG_DIR)
    validate_manifest()

    if options.qa_source == "google-cloud":
        return _run_google_cloud_qa(options, logger)
    if options.qa_source == "check-json":
        return _run_check_json_cloud_qa(options, logger)

    print("Barkr DB QA Pipeline")
    print()
    print("Scanning input/...")
    input_files = list(dict.fromkeys(options.input_files)) if options.input_files else discover_input_files(options.input_dir)
    print(f"Files found: {len(input_files)}")
    if not input_files:
        return 0

    batches = []
    try:
        for path in input_files:
            if path.suffix.lower() != ".json" or not path.is_file():
                raise InputValidationError(f"Input file must be an existing JSON file: {path}")
            batch = _filter_batch(load_and_validate_input_file(path), options.asset_types)
            if not batch.records:
                continue
            batches.append(batch)
            print(f"Processing: {path.name}")
            print(f"Records: {len(batch.records)}")
            print("Asset types:")
            for asset_type, count in sorted(batch.asset_type_counts.items()):
                print(f"  {asset_type}: {count}")
    except InputValidationError as exc:
        print(f"FAILED: {exc}")
        logger.exception("Input validation failed: %s", exc)
        return 1

    if not batches:
        selected = ", ".join(options.asset_types) if options.asset_types else "requested"
        print(f"No {selected} records found in the local input folder.")
        return 0

    totals = print_source_inventory(batches)
    by_source = options.select_by_source or options.prompt_source_limits or options.per_source_limit is not None
    if by_source:
        batches = select_source_batches(batches, totals, limit=options.per_source_limit, prompt=options.prompt_source_limits)
    else:
        batches = _limit_batches(batches, options.listing_limit)
    if not batches:
        print("No listings selected. No database connection or writes performed.")
        return 0
    asset_types = {normalize_asset_type(asset_type) for batch in batches for asset_type in batch.asset_type_counts}
    asset_types = {asset_type for asset_type in asset_types if asset_type}
    require_full_schema = _require_full_schema()
    required_tables = required_tables_for_asset_types(asset_types, require_full_schema=require_full_schema)
    asset_folder = _asset_folder_name(batches)
    report_run_dir = _create_report_run_dir(asset_folder)

    if options.dry_run:
        _write_dry_run_reports(batches, required_tables, report_run_dir)
        print()
        print("Dry run complete.")
        print(f"Required tables: {len(required_tables)}")
        print("Writes performed: 0")
        return 0

    print()
    print("Connecting to Cloud SQL PostgreSQL...")
    config = load_config(PROJECT_ROOT)
    conn = None
    try:
        conn = connect(config)
        print(f"Connected: {config.dbname}")
        print()
        print("Checking schema...")
        if _local_selective_schema_mode():
            print("Local schema mode enabled.")
            print(LOCAL_TEST_SCHEMA_WARNING)
            schema_status = ensure_local_test_schema(conn, required_tables, logger)
            coverage = schema_status
            print(f"Required tables for this batch: {len(required_tables)}")
            print(f"Existing: {coverage.existing_before}")
            if coverage.created_tables:
                print("Created:")
                for table in coverage.created_tables:
                    print(f"  {table}")
            print("Schema status: READY")
        else:
            schema_status = ensure_barkr_schema(conn, PROJECT_ROOT, required_tables, logger)
            coverage = schema_status.coverage
            print(f"Required tables: {len(required_tables)}")
            print(f"Existing tables: {len(coverage.existing_tables)}")
            print(f"Schema status: {'READY' if coverage.is_ready else 'MISSING'}")
            if schema_status.initialized:
                print(f"Initialized from: {schema_status.ddl_path}")

        if options.mode == "verify-only":
            return _run_verify_only(conn, batches, True, report_run_dir)

        if options.mode == "seed-and-verify":
            if not _allow_local_seed():
                print("FAILED: seed-and-verify requires APP_ENV=local and ALLOW_LOCAL_SEED=true.")
                return 1
            return _run_seed_and_verify(conn, batches, report_run_dir,
                                       archive_inputs=options.listing_limit is None and not by_source,
                                       group_by_source=by_source)
    except SchemaInitializationError as exc:
        print("ERROR:")
        print(exc)
        logger.error("Schema initialization blocked: %s", exc)
        return 1
    except Exception as exc:
        guidance = _connection_failure_guidance(exc, config if "config" in locals() else None)
        if guidance:
            print("FAILED: database connection is not ready.")
            print(guidance)
        else:
            print(f"FAILED: {exc}")
        logger.exception("DB QA pipeline failed: %s", exc)
        return 1
    finally:
        if conn:
            conn.close()

    return 0


def default_pipeline_mode() -> str:
    if _allow_local_seed():
        return "seed-and-verify"
    return "verify-only"


def _run_google_cloud_qa(options: PipelineOptions, logger) -> int:
    selected = options.asset_types or ("artwork", "card", "watch", "jewelry", "jet", "memorabilia", "car", "gpu")
    required_tables = required_tables_for_asset_types(set(selected), require_full_schema=False)
    asset_label = "All" if len(selected) > 1 else selected[0].title()
    report_run_dir = _create_report_run_dir(asset_label)
    config = load_config(PROJECT_ROOT)
    if config.qa_source_mode != "READ_ONLY":
        print("FAILED: QA_SOURCE_MODE must be READ_ONLY for Google Cloud QA.")
        return 1

    print("Barkr DB QA Pipeline")
    print()
    print("QA source: Google Cloud SQL")
    print(f"Asset type: {asset_label}")
    print("Connecting to Cloud SQL PostgreSQL...")
    conn = None
    try:
        conn = connect(config)
        if hasattr(conn, "set_session"):
            conn.set_session(readonly=True, autocommit=False)
        print(f"Connected: {config.dbname}")

        table_names = _resolve_table_names(conn)
        missing = [table for table in required_tables if table not in table_names]
        if missing:
            print(f"FAILED: Cloud SQL is missing required table(s): {', '.join(missing)}")
            return 1

        records = (discover_cloud_records(conn, selected, include_source=True) if options.balanced_sample
                   else discover_cloud_records(conn, selected))
        if options.listing_limit is not None:
            total_discovered = len(records)
            records = records[:options.listing_limit]
            print(f"Listing limit: {options.listing_limit}; selected {len(records)} of {total_discovered} matching records.")
        if not records:
            print("No matching records were found in Google Cloud SQL.")
            return 0
        counts = Counter(str(record["asset_type"]) for record in records)
        batch = InputBatch(
            path=Path(f"google_cloud_{'_'.join(selected)}.json"),
            records=tuple(records),
            asset_type_counts=dict(counts),
            source_available=False,
            source_name="GOOGLE_CLOUD_SQL",
        )
        batches = select_balanced_asset_batches([batch]) if options.balanced_sample else [batch]
        total_selected = sum(len(item.records) for item in batches)
        print(f"Records discovered: {len(records)}")
        if options.balanced_sample:
            print(f"Records selected for QA: {total_selected}")
        print("Running query-based Cloud SQL QA...")
        verification = verify_batches(conn, batches)
        _write_verification_reports(
            batches, verification.rows, loaded_records=0, load_failures=0,
            records_found=verification.records_found, missing_records=verification.missing_records,
            verification_queries=verification.queries, report_run_dir=report_run_dir,
            group_by_asset=True,
        )
        _print_verification_summary(verification.rows, verification.records_found, total_selected)
        return 0 if not any(row["status"] in FAILURE_STATUSES for row in verification.rows) else 1
    except Exception as exc:
        guidance = _connection_failure_guidance(exc, config)
        print("FAILED: database connection is not ready." if guidance else f"FAILED: {exc}")
        if guidance:
            print(guidance)
        logger.exception("Google Cloud QA failed: %s", exc)
        return 1
    finally:
        if conn:
            conn.close()


def _run_check_json_cloud_qa(options: PipelineOptions, logger) -> int:
    supported = ("artwork", "card", "watch", "jewelry", "jet", "memorabilia", "car", "gpu")
    selected = tuple(asset.lower() for asset in (options.asset_types or supported) if asset.lower() in supported)
    if not selected:
        print("FAILED: Check JSON QA supports Artwork, Card, Watch, Jewelry, Jet, Memorabilia, Car, and GPU.")
        return 1

    print("Barkr DB QA Pipeline")
    print()
    print("QA mode: Check JSON -> Cloud Database QA")
    print(f"Asset type: {'All' if len(selected) == len(supported) else ', '.join(a.title() for a in selected)}")
    print(f"Scanning {options.check_dir}/...")
    files = discover_input_files(options.check_dir)
    print(f"JSON files found: {len(files)}")
    if not files:
        print("Add expected/source JSON files to check/ and run this mode again.")
        return 0

    allowed = {asset.lower() for asset in selected}
    batches: list[InputBatch] = []
    try:
        for path in files:
            hint = _check_asset_type_from_filename(path.name)
            if hint and hint not in allowed:
                continue
            batch = load_and_validate_input_file(
                path,
                allowed_asset_types=allowed,
                default_asset_type=hint,
            )
            if not batch.records:
                continue
            batch = InputBatch(
                path=batch.path,
                records=tuple(_normalize_check_cloud_record(record) for record in batch.records),
                asset_type_counts=batch.asset_type_counts,
                source_available=True,
                source_name="CHECK_JSON_EXPECTED_SOURCE",
            )
            batches.append(batch)
            print(f"  {path.name}: {len(batch.records)} selected record(s)")
    except InputValidationError as exc:
        print(f"FAILED: {exc}")
        logger.exception("Check JSON validation failed: %s", exc)
        return 1

    if not batches:
        print("No matching supported asset records were found in check/.")
        return 0

    batches = _limit_batches(batches, options.listing_limit)
    selected_types = {
        normalized
        for batch in batches
        for asset in batch.asset_type_counts
        if (normalized := normalize_asset_type(asset))
    }
    required_tables = required_tables_for_asset_types(selected_types, require_full_schema=False)
    asset_label = "All" if selected_types == set(supported) else ",".join(a.title() for a in selected if a in selected_types)
    report_run_dir = _create_report_run_dir(f"Check_{asset_label}")
    config = load_config(PROJECT_ROOT)
    if config.qa_source_mode != "READ_ONLY":
        print("FAILED: QA_SOURCE_MODE must be READ_ONLY for Check JSON -> Cloud Database QA.")
        return 1

    conn = None
    try:
        conn = connect(config)
        if hasattr(conn, "set_session"):
            conn.set_session(readonly=True, autocommit=False)
        print(f"Connected read-only: {config.dbname}")
        table_names = _resolve_table_names(conn)
        missing = [table for table in required_tables if table not in table_names]
        if missing:
            print(f"FAILED: Cloud SQL is missing required table(s): {', '.join(missing)}")
            return 1

        total = sum(len(batch.records) for batch in batches)
        print(f"Expected records: {total}")
        print("Comparing mapped fields and relationships with focused read-only queries...")
        verification = verify_batches(conn, batches)
        _write_verification_reports(
            batches,
            verification.rows,
            loaded_records=0,
            load_failures=0,
            records_found=verification.records_found,
            missing_records=verification.missing_records,
            verification_queries=verification.queries,
            report_run_dir=report_run_dir,
            combined_report=True,
        )
        _print_verification_summary(verification.rows, verification.records_found, total)
        return 0 if not any(row["status"] in FAILURE_STATUSES for row in verification.rows) else 1
    except Exception as exc:
        guidance = _connection_failure_guidance(exc, config)
        print("FAILED: database connection is not ready." if guidance else f"FAILED: {exc}")
        if guidance:
            print(guidance)
        logger.exception("Check JSON Cloud QA failed: %s", exc)
        return 1
    finally:
        if conn:
            conn.close()



def _normalize_check_cloud_record(record: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(record)
    for canonical_key, source_key in {
        "auction_house": "source_name",
        "auction_title": "sale_title",
        "auction_url": "sale_url",
        "lot_number": "asset_number",
        "lot_url": "asset_url",
    }.items():
        if canonical_key not in normalized and source_key in normalized:
            normalized[canonical_key] = normalized[source_key]
    prices = normalized.get("asset_price")
    if isinstance(prices, list):
        currencies = {str(item.get("currency")).strip() for item in prices if isinstance(item, dict) and item.get("currency") is not None}
        if len(currencies) == 1 and "currency" not in normalized:
            normalized["currency"] = next(iter(currencies))
    return normalized

def _check_asset_type_from_filename(filename: str) -> str | None:
    stem = Path(filename).stem.lower()
    for asset in ("artwork", "card", "watch", "jewelry", "jet", "memorabilia", "car", "gpu"):
        if stem == asset or stem.startswith(asset + "_"):
            return asset
    return None


def _limit_batches(batches: list[InputBatch], limit: int | None) -> list[InputBatch]:
    if limit is None:
        return batches
    total = sum(len(batch.records) for batch in batches)
    selected = []
    remaining = limit
    for batch in batches:
        if remaining == 0:
            break
        records = batch.records[:remaining]
        if records:
            selected.append(replace(batch, records=records, source_record_indices=batch.source_record_indices[:len(records)], asset_type_counts=dict(Counter(
                str(record["asset_type"]) for record in records
            ))))
            remaining -= len(records)
    print(f"Listing limit: {limit}; selected {min(limit, total)} of {total} matching records.")
    return selected


def _filter_batch(batch: InputBatch, asset_types: tuple[str, ...]) -> InputBatch:
    if not asset_types:
        return batch
    selected = {value.lower() for value in asset_types}
    indices = batch.source_record_indices or tuple(range(1, len(batch.records) + 1))
    matched = [(index, record) for index, record in zip(indices, batch.records)
               if str(record.get("asset_type", "")).lower() in selected]
    records = tuple(record for _, record in matched)
    counts = Counter(str(record.get("asset_type")) for record in records)
    return InputBatch(
        path=batch.path,
        records=records,
        asset_type_counts=dict(counts),
        source_available=batch.source_available,
        source_name=batch.source_name,
        source_record_indices=tuple(index for index, _ in matched),
    )


def _connection_failure_guidance(exc: Exception, config) -> str | None:
    message = str(exc).lower()
    if "connection refused" not in message and "server closed the connection unexpectedly" not in message:
        return None
    host = getattr(config, "host", None)
    port = getattr(config, "port", None)
    if host not in {"127.0.0.1", "localhost"}:
        return None
    lines = [
        f"The pipeline is configured for {host}:{port}, but Cloud SQL proxy is not accepting a usable connection.",
        "",
        "Open a separate PowerShell terminal and keep this running:",
        r'cd "C:\Users\Globalco\Desktop\Automated Database QA\CRUD\barkr-database-qa"',
        r".\cloud-sql-proxy.exe --port 5433 barker-365316:us-central1:barker",
        "",
        "If the proxy prints invalid_grant, invalid_rapt, or could not find default credentials, refresh Google ADC first:",
        "gcloud auth application-default login",
        "",
        "Then run python main.py again in this terminal.",
    ]
    return "\n".join(lines)


def _run_seed_and_verify(conn, batches: list[InputBatch], report_run_dir: Path, *, archive_inputs: bool = True,
                         group_by_source: bool = False) -> int:
    print()
    total_records = sum(len(batch.records) for batch in batches)
    print(f"Loading {total_records} records...")
    stats = load_batches(conn, batches, setup_logger(LOG_DIR), progress=_print_load_progress,
                         **({"group_by_source": True} if group_by_source else {}))
    print(f"Successful: {stats.inserted_records + stats.reused_records}")
    print(f"Inserted: {stats.inserted_records}")
    print(f"Reused: {stats.reused_records}")
    print(f"Failed: {stats.failed_records}")
    print()
    print("Running post-push DB QA...")
    verification = verify_batches(conn, batches)
    _write_verification_reports(
        batches,
        verification.rows,
        loaded_records=stats.inserted_records + stats.reused_records,
        inserted_records=stats.inserted_records,
        reused_records=stats.reused_records,
        load_failures=stats.failed_records,
        records_found=verification.records_found,
        missing_records=verification.missing_records,
        verification_queries=verification.queries,
        report_run_dir=report_run_dir,
    )
    _print_verification_summary(verification.rows, verification.records_found, sum(len(batch.records) for batch in batches))
    passed = stats.failed_records == 0 and not any(row["status"] in FAILURE_STATUSES for row in verification.rows)
    if passed and archive_inputs:
        archived_paths = _archive_successful_inputs(batches)
        if archived_paths:
            print()
            print("Archived input files:")
            for path in archived_paths:
                print(path)
    elif passed:
        print("Limited run complete. Original input files kept for future runs.")
    return 0 if passed else 1


def _print_load_progress(index: int, total: int, record: dict[str, Any], status: str) -> None:
    asset_type = record.get("asset_type") or "Unknown"
    json_id = record.get("ID") or "missing-id"
    print(f"[{index}/{total}] {status}: {asset_type} {json_id} | source_name: {source_label(record_source_name(record))}", flush=True)


def _run_verify_only(conn, batches: list[InputBatch], schema_ready: bool, report_run_dir: Path) -> int:
    print()
    print("Running post-push DB QA...")
    if not schema_ready:
        print("FAILED: schema is not ready.")
        return 1
    verification = verify_batches(conn, batches)
    _write_verification_reports(
        batches,
        verification.rows,
        loaded_records=0,
        load_failures=0,
        records_found=verification.records_found,
        missing_records=verification.missing_records,
        verification_queries=verification.queries,
        report_run_dir=report_run_dir,
    )
    _print_verification_summary(verification.rows, verification.records_found, sum(len(batch.records) for batch in batches))
    return 0 if not any(row["status"] in FAILURE_STATUSES for row in verification.rows) else 1


def _write_dry_run_reports(batches: list[InputBatch], required_tables: tuple[str, ...], report_run_dir: Path) -> None:
    for batch in batches:
        rows = []
        for record in batch.records:
            for field, expected in record.items():
                rows.append(
                    {
                        "json_id": record.get("ID"),
                        "asset_type": record.get("asset_type"),
                        "field": field,
                        "table": None,
                        "column": None,
                        "expected": expected,
                        "actual": None,
                        "status": "NOT_MAPPED",
                        "reason": "Dry run validates input and schema coverage only; no PostgreSQL readback was performed.",
                    }
                )
        summary = {
            "input_file": batch.path.name,
            "qa_source": batch.source_name,
            "source_json_available": batch.source_available,
            "total_records": len(batch.records),
            "successfully_loaded_records": 0,
            "load_failures": 0,
            "records_found_in_db": 0,
            "missing_db_records": 0,
            "total_fields_checked": 0,
            "passed_fields": 0,
            "failed_fields": 0,
            "not_mapped_fields": len(rows),
            "type_errors": 0,
            "duplicate_records": 0,
            "asset_type_counts": batch.asset_type_counts,
            "required_tables": list(required_tables),
            "ddl_path": str(authoritative_ddl_path(PROJECT_ROOT).resolve()),
        }
        rows = normalize_report_statuses(rows)
        stem = batch.path.stem
        json_path = report_run_dir / f"{stem}_qa_report.json"
        csv_path = report_run_dir / f"{stem}_qa_report.csv"
        summary_path = report_run_dir / f"{stem}_summary.json"
        json_path.write_text(json.dumps(rows, indent=2, default=str) + "\n", encoding="utf-8")
        summary_path.write_text(json.dumps(summary, indent=2, default=str) + "\n", encoding="utf-8")
        with csv_path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=["json_id", "asset_type", "table", "column", "expected", "actual", "status", "reason"], extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
        print()
        print("Reports generated:")
        print(json_path)
        print(csv_path)
        print(summary_path)


def _write_verification_reports(
    batches: list[InputBatch],
    rows: list[dict[str, Any]],
    *,
    loaded_records: int,
    inserted_records: int = 0,
    reused_records: int = 0,
    load_failures: int,
    records_found: int,
    missing_records: int,
    verification_queries: list[dict[str, Any]],
    report_run_dir: Path,
    combined_report: bool = False,
    group_by_asset: bool = False,
) -> None:
    if combined_report:
        _write_combined_verification_report(
            batches, rows, loaded_records=loaded_records, inserted_records=inserted_records,
            reused_records=reused_records, load_failures=load_failures,
            records_found=records_found, missing_records=missing_records,
            verification_queries=verification_queries, report_run_dir=report_run_dir,
        )
        return

    rows_by_file = {batch.path.name: [] for batch in batches}
    record_to_file = {record.get("ID"): batch.path.name for batch in batches for record in batch.records}
    for row in rows:
        rows_by_file.setdefault(record_to_file.get(row.get("json_id"), batches[0].path.name), []).append(row)

    for batch in batches:
        file_rows = rows_by_file.get(batch.path.name, [])
        file_queries = [
            {key: value for key, value in query.items() if key != "source_file"}
            for query in verification_queries
            if query.get("source_file") == batch.path.name
        ]
        tables_checked = sorted({row["table"] for row in file_rows if row.get("table")})
        if not tables_checked:
            asset_types = {normalize_asset_type(asset_type) for asset_type in batch.asset_type_counts}
            asset_types = {asset_type for asset_type in asset_types if asset_type}
            tables_checked = list(required_tables_for_asset_types(asset_types, require_full_schema=False))
        status_counts = Counter(str(row.get("status")) for row in file_rows)
        mapping_status_counts = Counter(str(row.get("mapping_status")) for row in file_rows if row.get("mapping_status"))
        value_status_counts = Counter(str(row.get("value_status")) for row in file_rows if row.get("value_status"))
        category_counts = Counter(str(row.get("check_category") or "LEGACY_FIELD_CHECK") for row in file_rows)
        table_counts = Counter(str(row.get("table") or row.get("source_table") or "UNMAPPED") for row in file_rows)
        severity_counts = Counter(str(row.get("severity") or ("INFO" if row.get("status") == "PASS" else "ERROR")) for row in file_rows)
        failed_checks = sum(count for status, count in status_counts.items() if status in FAILURE_STATUSES)
        summary = {
            "input_file": batch.path.name,
            "total_records": len(batch.records),
            "tables_scanned": len(tables_checked),
            "tables_checked": tables_checked,
            "successfully_loaded_records": loaded_records,
            "inserted_records": inserted_records,
            "reused_records": reused_records,
            "failed_records": load_failures,
            "load_failures": load_failures,
            "records_found_in_db": records_found,
            "missing_db_records": missing_records,
            "total_fields_checked": len([row for row in file_rows if row["status"] != "NOT_MAPPED"]),
            "passed_fields": len([row for row in file_rows if row["status"] == "PASS"]),
            "failed_fields": len([row for row in file_rows if row["status"] == "FAIL"]),
            "not_mapped_fields": len([row for row in file_rows if row["status"] == "NOT_MAPPED"]),
            "type_errors": len([row for row in file_rows if row["status"] == "TYPE_ERROR"]),
            "duplicate_records": 0,
            "total_checks": len(file_rows),
            "passed_checks": status_counts.get("PASS", 0),
            "failed_checks": failed_checks,
            "missing_records": status_counts.get("MISSING_RECORD", 0) + status_counts.get("MISSING_DB_RECORD", 0),
            "orphan_foreign_keys": status_counts.get("ORPHAN_FOREIGN_KEY", 0),
            "duplicate_findings": status_counts.get("DUPLICATE", 0),
            "query_errors": status_counts.get("QUERY_ERROR", 0),
            "not_verifiable_checks": status_counts.get("NOT_VERIFIABLE", 0),
            "skipped_checks": status_counts.get("SKIPPED_DEPENDENCY_FAILURE", 0),
            "status_counts": dict(status_counts),
            "mapping_status_counts": dict(mapping_status_counts),
            "value_status_counts": dict(value_status_counts),
            "status_counts_by_category": dict(category_counts),
            "status_counts_by_table": dict(table_counts),
            "status_counts_by_severity": dict(severity_counts),
            "overall_status": "FAIL" if failed_checks or load_failures else "PASS",
            "failure_reasons": list(dict.fromkeys(
                str(row.get("message") or row.get("reason"))
                for row in file_rows
                if row.get("status") in FAILURE_STATUSES and (row.get("message") or row.get("reason"))
            )),
            "asset_type_counts": batch.asset_type_counts,
            "verification_queries": file_queries,
        }
        if group_by_asset:
            combined_dir = report_run_dir / "_combined"
            combined_dir.mkdir(parents=True, exist_ok=True)
            _write_report_files(combined_dir, batch.path.stem, file_rows, summary, source_records=batch.records, write_docx=False)
            group_database_report_files(combined_dir, batch.path.stem, output_dir=report_run_dir)
            print(f"Reports grouped by asset type: {report_run_dir}")
        else:
            _write_report_files(report_run_dir, batch.path.stem, file_rows, summary, source_records=batch.records)



def _write_combined_verification_report(
    batches: list[InputBatch],
    rows: list[dict[str, Any]],
    *,
    loaded_records: int,
    inserted_records: int,
    reused_records: int,
    load_failures: int,
    records_found: int,
    missing_records: int,
    verification_queries: list[dict[str, Any]],
    report_run_dir: Path,
) -> None:
    report_run_dir.mkdir(parents=True, exist_ok=True)
    file_summaries = []
    for batch in batches:
        file_rows = [row for row in rows if row.get("source_file") == batch.path.name]
        file_queries = [
            {key: value for key, value in query.items() if key != "source_file"}
            for query in verification_queries
            if query.get("source_file") == batch.path.name
        ]
        status_counts = Counter(str(row.get("status")) for row in file_rows)
        mapping_status_counts = Counter(str(row.get("mapping_status")) for row in file_rows if row.get("mapping_status"))
        value_status_counts = Counter(str(row.get("value_status")) for row in file_rows if row.get("value_status"))
        category_counts = Counter(str(row.get("check_category") or "LEGACY_FIELD_CHECK") for row in file_rows)
        table_counts = Counter(str(row.get("table") or row.get("source_table") or "UNMAPPED") for row in file_rows)
        severity_counts = Counter(str(row.get("severity") or ("INFO" if row.get("status") == "PASS" else "ERROR")) for row in file_rows)
        failed_checks = sum(count for status, count in status_counts.items() if status in FAILURE_STATUSES)
        missing_ids = {
            str(row.get("json_id"))
            for row in file_rows
            if str(row.get("check_id") or "").startswith(("EXISTS-ASSET-PROCESSING", "EXISTS-ASSET-LISTING", "EXISTS-SALE-EVENT")) and row.get("status") == "MISSING_RECORD"
        }
        file_missing_records = len(missing_ids)
        file_records_found = max(0, len(batch.records) - file_missing_records)
        overall_status = "FAIL" if failed_checks else "PARTIAL" if status_counts.get("NOT_MAPPED", 0) or status_counts.get("NOT_VERIFIABLE", 0) else "PASS"
        summary = {
            "input_file": batch.path.name,
            "qa_source": batch.source_name or "CHECK_JSON_EXPECTED_SOURCE",
            "source_json_available": batch.source_available,
            "total_records": len(batch.records),
            "tables_scanned": len(table_counts),
            "tables_checked": sorted(table for table in table_counts if table != "UNMAPPED"),
            "successfully_loaded_records": 0,
            "inserted_records": 0,
            "reused_records": 0,
            "failed_records": 0,
            "load_failures": 0,
            "records_found_in_db": file_records_found,
            "missing_db_records": file_missing_records,
            "total_fields_checked": sum(1 for row in file_rows if row.get("status") != "NOT_MAPPED"),
            "passed_fields": status_counts.get("PASS", 0),
            "failed_fields": sum(1 for row in file_rows if row.get("status") == "FAIL"),
            "not_mapped_fields": status_counts.get("NOT_MAPPED", 0),
            "type_errors": status_counts.get("TYPE_ERROR", 0),
            "duplicate_records": 0,
            "total_checks": len(file_rows),
            "passed_checks": status_counts.get("PASS", 0),
            "failed_checks": failed_checks,
            "missing_records": status_counts.get("MISSING_RECORD", 0) + status_counts.get("MISSING_DB_RECORD", 0),
            "orphan_foreign_keys": status_counts.get("ORPHAN_FOREIGN_KEY", 0),
            "duplicate_findings": status_counts.get("DUPLICATE", 0),
            "query_errors": status_counts.get("QUERY_ERROR", 0),
            "not_verifiable_checks": status_counts.get("NOT_VERIFIABLE", 0),
            "skipped_checks": status_counts.get("SKIPPED_DEPENDENCY_FAILURE", 0),
            "status_counts": dict(status_counts),
            "mapping_status_counts": dict(mapping_status_counts),
            "value_status_counts": dict(value_status_counts),
            "status_counts_by_category": dict(category_counts),
            "status_counts_by_table": dict(table_counts),
            "status_counts_by_severity": dict(severity_counts),
            "overall_status": overall_status,
            "failure_reasons": list(dict.fromkeys(
                str(row.get("message") or row.get("reason"))
                for row in file_rows
                if row.get("status") in FAILURE_STATUSES and (row.get("message") or row.get("reason"))
            )),
            "asset_type_counts": batch.asset_type_counts,
            "verification_queries": file_queries,
        }
        file_report_dir = report_run_dir / batch.path.stem
        file_report_dir.mkdir(parents=True, exist_ok=True)
        _write_report_files(file_report_dir, batch.path.stem, file_rows, summary, source_records=batch.records)
        file_summaries.append({
            "input_file": batch.path.name,
            "report_folder": batch.path.stem,
            "overall_status": overall_status,
            "records": len(batch.records),
            "total_checks": len(file_rows),
            "passed_checks": summary["passed_checks"],
            "failed_checks": failed_checks,
            "missing_db_records": file_missing_records,
        })

    index = {
        "report_type": "CHECK_JSON_CLOUD_DATABASE_QA_INDEX",
        "input_files": len(batches),
        "overall_status": "FAIL" if any(item["overall_status"] == "FAIL" for item in file_summaries) else "PARTIAL" if any(item["overall_status"] == "PARTIAL" for item in file_summaries) else "PASS",
        "files": file_summaries,
    }
    index_path = report_run_dir / "run_summary.json"
    index_path.write_text(json.dumps(normalize_report_statuses(index), indent=2, default=str) + "\n", encoding="utf-8")
    print()
    print("Per-file report bundles generated:")
    for item in file_summaries:
        print(report_run_dir / item["report_folder"])
    print(index_path)



def _write_report_files(
    report_run_dir: Path,
    stem: str,
    rows: list[dict[str, Any]],
    summary: dict[str, Any],
    *,
    source_records: tuple[dict[str, Any], ...] | list[dict[str, Any]] = (),
    write_docx: bool = True,
) -> None:
    json_path = report_run_dir / f"{stem}_qa_report.json"
    csv_path = report_run_dir / f"{stem}_qa_report.csv"
    summary_path = report_run_dir / f"{stem}_summary.json"
    queries_path = report_run_dir / f"{stem}_verification_queries.json"
    verified_json_path = report_run_dir / f"{stem}_verified_report.json"
    verified_docx_path = report_run_dir / f"{stem}_verified_report.docx"
    write_verified_report(
        verified_json_path,
        str(summary.get("input_file") or f"{stem}.json"),
        source_records,
        rows,
        summary,
    )
    if write_docx:
        write_verified_report_docx(verified_docx_path, verified_json_path)
    query_report = _build_query_verification_report(summary, rows)
    public_rows = query_report["checks"]
    json_path.write_text(json.dumps(public_rows, indent=2, default=str) + "\n", encoding="utf-8")
    report_summary = {key: value for key, value in summary.items() if key != "verification_queries"}
    report_summary["verification_queries_file"] = queries_path.name
    report_summary["unique_query_templates"] = len(query_report["query_templates"])
    summary_path.write_text(json.dumps(normalize_report_statuses(report_summary), indent=2, default=str) + "\n", encoding="utf-8")
    queries_path.write_text(json.dumps(normalize_report_statuses(query_report), indent=2, default=str) + "\n", encoding="utf-8")
    template_ids = {query["sql"]: query["query_id"] for query in query_report["query_templates"]}
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        fieldnames = [
            "json_id", "asset_type", "table", "column", "expected_value", "actual_value", "resolved_value",
            "expected_mapping", "actual_mapping", "mapping_status", "value_status",
            "foreign_key_value", "corresponding_id_number", "fkey", "value", "sql_template_id", "query_parameters", "comparison_method",
            "status", "severity", "confidence", "message", "reason", "mapping_assessment", "value_assessment",
            "price_lookup", "foreign_key_evaluation",
        ]
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            csv_row = normalize_report_statuses(_query_reference_row(row, template_ids))
            for key in ("query_parameters", "record_identifier", "foreign_key", "source_evidence", "expected_mapping", "actual_mapping", "price_lookup"):
                if isinstance(csv_row.get(key), (dict, list)):
                    csv_row[key] = json.dumps(csv_row[key], default=str, sort_keys=True)
            writer.writerow(csv_row)
    notification_path = write_notification_summary(NOTIFICATION_DIR, _notification_summary(summary), json_path)
    print()
    print("Reports generated:")
    print(json_path)
    print(csv_path)
    print(summary_path)
    print(queries_path)
    print(verified_json_path)
    if write_docx:
        print(verified_docx_path)
    print(notification_path)


def _report_query_templates(queries: list[dict[str, Any]], rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Keep SQL once per file, independently of listing/sale IDs and check names."""
    templates = []
    template_ids: dict[str, str] = {}
    used_ids: set[str] = set()
    for entries in (queries, rows):
        for entry in entries:
            sql = str(entry.get("sql") or "").strip()
            if not sql or sql in template_ids:
                continue
            query_id = str(entry.get("query_id") or entry.get("sql_template_id") or "query")
            if query_id in used_ids:
                query_id = f"{query_id}_{hashlib.sha256(sql.encode('utf-8')).hexdigest()}"
            while query_id in used_ids:
                query_id += "_query"
            used_ids.add(query_id)
            template_ids[sql] = query_id
            templates.append({
                "query_id": query_id,
                "asset_type": entry.get("asset_type"),
                "purpose": entry.get("purpose") or entry.get("check_category"),
                "tables_queried": entry.get("tables_queried") or re.findall(r'(?:FROM|JOIN)\s+"([^\"]+)"', sql),
                "sql": sql,
                "parameters": entry.get("parameters", list((entry.get("query_parameters") or {}).keys())),
            })
    return templates, template_ids


def _query_reference_row(row: dict[str, Any], template_ids: dict[str, str]) -> dict[str, Any]:
    """Copy report metadata without altering verifier evidence or source values."""
    result = {key: value for key, value in row.items() if key not in {"sql", "sql_readable"}}
    if row.get("check_category") == "FOREIGN_KEY_RESOLUTION" and "corresponding_id_number" not in result:
        result["corresponding_id_number"] = row.get("referenced_record_identifier")
    sql = str(row.get("sql") or "").strip()
    if sql:
        result["sql_template_id"] = template_ids[sql]
    return result


def _build_query_verification_report(summary: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    queries = summary.get("verification_queries", [])
    rows_by_id: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        rows_by_id.setdefault(str(row.get("json_id")), []).append(row)

    query_templates, template_ids = _report_query_templates(queries, rows)
    record_checks = []
    for query in queries:
        query_id = template_ids.get(str(query.get("sql") or "").strip(), query.get("query_id"))
        for execution in query.get("executions", []):
            parameters = execution.get("parameters", {})
            json_id = execution.get("json_id") or parameters.get("json_id")
            check_id = execution.get("check_id")
            candidate_rows = rows_by_id.get(str(json_id), [])
            field_rows = [row for row in candidate_rows if row.get("check_id") == check_id] if check_id else candidate_rows
            status_counts: dict[str, int] = {}
            for row in field_rows:
                status = str(row.get("status"))
                status_counts[status] = status_counts.get(status, 0) + 1
            failed = sum(count for status, count in status_counts.items() if status != "PASS")
            record_check = {
                "sequence": execution.get("sequence"),
                "json_id": json_id,
                "query": {
                    "query_id": query_id,
                    "parameters": parameters,
                },
                "expected_result": {row["field"]: row.get("expected") for row in field_rows},
                "actual_result": {row["field"]: row.get("actual") for row in field_rows},
                "comparison": {
                    "status": "PASS" if failed == 0 else "FAIL",
                    "fields_checked": len(field_rows),
                    "passed": status_counts.get("PASS", 0),
                    "failed": failed,
                    "status_counts": status_counts,
                },
            }
            if check_id:
                record_check["check_id"] = check_id
                record_check["fkey"] = execution.get("foreign_key_value")
                record_check["value"] = execution.get("value")
            if len(field_rows) == 1 and field_rows[0].get("check_category") == "FOREIGN_KEY_RESOLUTION":
                record_check["corresponding_id_number"] = field_rows[0].get("referenced_record_identifier")
            if len(field_rows) == 1:
                for key in ("price_lookup", "foreign_key_evaluation"):
                    if key in field_rows[0]:
                        record_check[key] = field_rows[0][key]
            record_checks.append(record_check)

    return {
        "report_type": "post_push_database_verification",
        "format_version": 2,
        "input_file": summary.get("input_file"),
        "qa_source": summary.get("qa_source", "LOCAL_INPUT"),
        "source_json_available": summary.get("source_json_available", True),
        "summary": {
            "total_checks": summary.get("total_checks", len(rows)),
            "passed_checks": summary.get("passed_checks", len([row for row in rows if row.get("status") == "PASS"])),
            "failed_checks": summary.get("failed_checks", len([row for row in rows if row.get("status") in FAILURE_STATUSES])),
            "missing_records": summary.get("missing_records", 0),
            "orphan_foreign_keys": summary.get("orphan_foreign_keys", 0),
            "duplicate_findings": summary.get("duplicate_findings", 0),
            "query_errors": summary.get("query_errors", 0),
            "skipped_checks": summary.get("skipped_checks", 0),
            "overall_status": summary.get("overall_status"),
        },
        "query_templates": query_templates,
        "checks": [_query_reference_row(_format_qa_result(row), template_ids) for row in rows],
        "record_checks": record_checks,
    }


def _format_qa_result(row: dict[str, Any]) -> dict[str, Any]:
    """Keep the familiar flat result while making FK linkage unambiguous."""
    if not row.get("qa_run_id"):
        return normalize_report_statuses(row)

    source_evidence = row.get("source_evidence") or {}
    source_available = bool(source_evidence.get("original_json_available"))
    category = row.get("check_category")
    result: dict[str, Any] = {
        "qa_run_id": row.get("qa_run_id"),
        "qa_result_id": row.get("qa_result_id"),
        "source_file": row.get("source_file"),
        "record_index": row.get("record_index"),
        "json_id": row.get("json_id"),
        "asset_type": row.get("asset_type"),
        "check_id": row.get("check_id"),
        "check_category": category,
        "field": row.get("field"),
        "table": row.get("table"),
        "column": row.get("column"),
        "record_identifier": row.get("record_identifier") or {"json_id": row.get("json_id")},
        "expected_mapping": row.get("expected_mapping"),
        "actual_mapping": row.get("actual_mapping"),
        "mapping_status": row.get("mapping_status", "NOT_APPLICABLE"),
        "value_status": row.get("value_status", "NOT_APPLICABLE"),
    }
    for key in ("price_row_results", "price_business_key", "price_lookup", "foreign_key_evaluation", "verification_scope", "workbook_rule", "evaluation_mode", "formula_inputs", "rule_expected_value"):
        if key in row:
            result[key] = row[key]

    if category == "FOREIGN_KEY_RESOLUTION":
        source_table = row.get("source_table")
        source_column = row.get("source_column")
        referenced_table = row.get("referenced_table")
        referenced_column = row.get("referenced_column")
        resolved_column = row.get("resolved_column")
        source_id = row.get("foreign_key_value")
        referenced_id = row.get("referenced_record_identifier")
        result["corresponding_id_number"] = referenced_id
        resolved_value = row.get("resolved_value")
        result["foreign_key_check"] = _format_foreign_key_path(
            row,
            source_table,
            source_column,
            source_id,
            referenced_table,
            referenced_column,
            referenced_id,
            resolved_column,
            resolved_value,
        )
    else:
        result["actual_value"] = row.get("actual_value")

    if source_available:
        result["expected_value"] = row.get("expected_value")
    result["sql_template_id"] = row.get("sql_template_id")
    result["sql"] = row.get("sql")
    result["sql_readable"] = row.get("sql_readable")
    result["query_parameters"] = row.get("query_parameters") or {}
    result["query_executed"] = row.get("query_executed")
    result["comparison_method"] = row.get("comparison_method")
    result["status"] = row.get("status")
    result["status_basis"] = (
        {"NO_PRICE_ROWS": "PRICE_ROW_AVAILABILITY", "QUERY_ERROR": "SQL_EXECUTION",
         "PARENT_LISTING_UNRESOLVED": "PARENT_RESOLUTION"}.get((row.get("price_lookup") or {}).get("result"), "DATABASE_RELATIONSHIP_INTEGRITY")
        if category == "FOREIGN_KEY_RESOLUTION" and not source_available
        else row.get("comparison_method")
    )
    result["severity"] = row.get("severity")
    result["confidence"] = row.get("confidence")
    if (category == "FOREIGN_KEY_RESOLUTION" and row.get("status") == "PASS"
            and row.get("foreign_key_evaluation", "EVALUATED") == "EVALUATED"):
        source_locator = list((row.get("query_parameters") or {}).items())
        if str(row.get("asset_type", "")).strip().lower() == "memorabilia" and source_locator:
            locator_name, locator_value = source_locator[0]
            result["message"] = (
                f"Start at {row.get('source_table')} where {locator_name}={locator_value!r}; "
                f"read {row.get('source_column')}={row.get('foreign_key_value')!r}; follow that ID to "
                f"{row.get('referenced_table')}.{row.get('referenced_column')} and read "
                f"{row.get('resolved_column')}={row.get('resolved_value')!r}."
            )
        else:
            result["message"] = (
                f"Start at {row.get('source_table')}.{row.get('source_column')}={row.get('foreign_key_value')!r}; "
                f"follow that ID to {row.get('referenced_table')}.{row.get('referenced_column')}="
                f"{row.get('referenced_record_identifier')!r}; read {row.get('resolved_column')}="
                f"{row.get('resolved_value')!r}."
            )
    else:
        result["message"] = row.get("message") or row.get("reason")
    record_index = source_evidence.get("original_record_index", row.get("record_index"))
    json_id = row.get("json_id")
    array_index = record_index - 1 if isinstance(record_index, int) and record_index > 0 else None
    result["source_locator"] = {
        "source_file": row.get("source_file"),
        "record_index": record_index,
        "record_index_basis": "1-based",
        "json_array_index": array_index,
        "json_path": f"$[{array_index}]" if array_index is not None else None,
        "id_field": "ID",
        "id_value": json_id,
        "search_text": f'"ID": "{json_id}"' if json_id is not None else None,
        "source_record_status": "FOUND" if source_available else "NOT_AVAILABLE",
    }
    result["source_evidence"] = {
        "source_mode": source_evidence.get("source_mode") or "GOOGLE_CLOUD_SQL",
        "original_json_available": source_available,
        "source_record_found": source_available,
    }
    return normalize_report_statuses(result)


def _format_foreign_key_path(
    row: dict[str, Any],
    source_table: str | None,
    source_column: str | None,
    source_id: Any,
    referenced_table: str | None,
    referenced_column: str | None,
    referenced_id: Any,
    resolved_column: str | None,
    resolved_value: Any,
) -> dict[str, Any]:
    query_parameters = row.get("query_parameters") or {}
    step_1 = {
            "table": source_table,
            "id_name": source_column,
            "full_id_name": f"{source_table}.{source_column}",
            "id_value": source_id,
    }
    if str(row.get("asset_type", "")).strip().lower() == "memorabilia" and query_parameters:
        locator_name, locator_value = list(query_parameters.items())[0]
        step_1["row_identifier"] = {
            "id_name": locator_name,
            "full_id_name": f"{source_table}.{locator_name}",
            "id_value": locator_value,
        }
    path = {
        "step_1_start": step_1,
        "step_2_follow_id": {
            "from_id_name": f"{source_table}.{source_column}",
            "from_id_value": source_id,
            "to_id_name": f"{referenced_table}.{referenced_column}",
            "to_id_value": referenced_id,
        },
        "step_3_resolved_row": {
            "table": referenced_table,
            "id_name": referenced_column,
            "full_id_name": f"{referenced_table}.{referenced_column}",
            "id_value": referenced_id,
            "value_name": resolved_column,
            "value": resolved_value,
        },
    }
    lookup = row.get("price_lookup")
    if lookup:
        path = {"step_0_listing_to_price": dict(lookup), **path}
        evaluation = row.get("foreign_key_evaluation", "EVALUATED")
        for name in ("step_1_start", "step_2_follow_id", "step_3_resolved_row"):
            path[name]["evaluation"] = evaluation
            if evaluation != "EVALUATED":
                path[name]["blocked_by"] = lookup["result"]
                path[name]["null_interpretation"] = "VALUE_NOT_RETRIEVED"
    return path


def _notification_summary(summary: dict[str, Any]) -> dict[str, Any]:
    failed = int(summary.get("failed_fields", 0)) + int(summary.get("missing_db_records", 0)) + int(summary.get("type_errors", 0))
    asset_type_counts = summary.get("asset_type_counts", {})
    return {
        "status": "PASS" if failed == 0 and int(summary.get("load_failures", 0)) == 0 else "FAIL",
        "tables_scanned": summary.get("tables_scanned", len(summary.get("asset_type_counts", {}))),
        "asset_types": sorted(asset_type_counts),
        "asset_type_counts": asset_type_counts,
        "records_scanned": summary.get("total_records", 0),
        "checks_executed": summary.get("total_fields_checked", 0),
        "passed": summary.get("passed_fields", 0),
        "failed": failed,
        "warnings": summary.get("not_mapped_fields", 0),
        "errors": failed,
        "critical": 0,
    }


def _print_verification_summary(rows: list[dict[str, Any]], records_found: int, total_records: int) -> None:
    statuses = {}
    for row in rows:
        statuses[row["status"]] = statuses.get(row["status"], 0) + 1
    print(f"Records found: {records_found}/{total_records}")
    print(f"Fields checked: {len([row for row in rows if row['status'] != 'NOT_MAPPED'])}")
    for status in ("PASS", "FAIL", "MISSING_RECORD", "MISSING_DB_RECORD", "ORPHAN_FOREIGN_KEY", "DUPLICATE", "QUERY_ERROR", "SKIPPED_DEPENDENCY_FAILURE", "NOT_MAPPED", "NOT_VERIFIABLE", "TYPE_ERROR"):
        if status in statuses:
            print(f"{status}: {statuses[status]}")


def _require_full_schema() -> bool:
    return os.getenv("REQUIRE_FULL_SCHEMA", "true").strip().lower() not in {"0", "false", "no"}


def _allow_local_seed() -> bool:
    return os.getenv("APP_ENV", "").strip().lower() == "local" and os.getenv("ALLOW_LOCAL_SEED", "").strip().lower() == "true"


def _local_selective_schema_mode() -> bool:
    return os.getenv("APP_ENV", "").strip().lower() == "local" and not _require_full_schema()


def _create_report_run_dir(asset_folder: str) -> Path:
    _organize_existing_root_reports()
    now = _now_ist()
    date_dir = REPORT_DIR / now.strftime("%Y-%m-%d") / asset_folder
    run_dir = date_dir / now.strftime("%Y-%m-%d_%H-%M-%S_IST")
    run_dir = _unique_archive_path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir


def _asset_folder_name(batches: list[InputBatch]) -> str:
    asset_types = sorted({asset_type for batch in batches for asset_type in batch.asset_type_counts})
    if not asset_types:
        return "Unknown"
    return "_".join(_safe_folder_part(asset_type) for asset_type in asset_types)


def _safe_folder_part(value: str) -> str:
    safe = "".join(char if char.isalnum() else "_" for char in str(value).strip())
    return safe.strip("_") or "Unknown"


def _organize_existing_root_reports() -> None:
    if not REPORT_DIR.exists():
        return
    root_files = [path for path in REPORT_DIR.iterdir() if _is_generated_report_file(path)]
    if not root_files:
        return
    timestamp = _now_ist()
    archive_dir = REPORT_DIR / timestamp.strftime("%Y-%m-%d") / "Unknown" / timestamp.strftime("%Y-%m-%d_%H-%M-%S_IST")
    archive_dir = _unique_archive_path(archive_dir)
    archive_dir.mkdir(parents=True, exist_ok=True)
    for path in root_files:
        shutil.move(str(path), str(_unique_archive_path(archive_dir / path.name)))


def _is_generated_report_file(path: Path) -> bool:
    if not path.is_file() or path.name.startswith("."):
        return False
    return path.name.endswith(("_qa_report.json", "_qa_report.csv", "_summary.json", "_verification_queries.json"))


def _archive_successful_inputs(batches: list[InputBatch]) -> list[Path]:
    _organize_existing_history_files()
    timestamp = _now_ist()
    archive_dir = _history_run_dir(timestamp)
    archive_dir = _unique_archive_path(archive_dir)
    archive_dir.mkdir(parents=True, exist_ok=True)
    archived = []
    for batch in batches:
        if not batch.path.exists():
            continue
        target = _unique_archive_path(archive_dir / batch.path.name)
        shutil.move(str(batch.path), str(target))
        archived.append(target)
    return archived


def _organize_existing_history_files() -> None:
    if not INPUT_HISTORY_DIR.exists():
        return
    for path in INPUT_HISTORY_DIR.iterdir():
        if not path.is_file() or path.name.startswith("."):
            continue
        archive_dir = _history_run_dir(datetime.fromtimestamp(path.stat().st_mtime, tz=IST))
        archive_dir.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(_unique_archive_path(archive_dir / path.name)))

    for date_dir in [path for path in INPUT_HISTORY_DIR.iterdir() if path.is_dir()]:
        for path in date_dir.iterdir():
            if not path.is_file() or path.name.startswith(".") or path.suffix.lower() != ".json":
                continue
            file_time = datetime.fromtimestamp(path.stat().st_mtime, tz=IST)
            archive_dir = date_dir / f"{date_dir.name}_{file_time.strftime('%H-%M-%S')}_IST"
            archive_dir = _unique_archive_path(archive_dir)
            archive_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), str(_unique_archive_path(archive_dir / path.name)))


def _history_run_dir(timestamp: datetime) -> Path:
    return INPUT_HISTORY_DIR / timestamp.strftime("%Y-%m-%d") / timestamp.strftime("%Y-%m-%d_%H-%M-%S_IST")


def _unique_archive_path(path: Path) -> Path:
    if not path.exists():
        return path
    suffix = 1
    while True:
        candidate = path.with_name(f"{path.stem}_{suffix}{path.suffix}")
        if not candidate.exists():
            return candidate
        suffix += 1


def _now_ist() -> datetime:
    return datetime.now(IST)
