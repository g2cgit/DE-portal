"""Assemble per-asset report bundles from saved Database QA evidence."""
from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from pathlib import Path

from .schema_manifest import SUPPORTED_ASSET_TYPES, normalize_asset_type
from .verified_report_docx import write_verified_report_docx


REPORT_SUFFIXES = ("_qa_report.json", "_qa_report.csv", "_summary.json",
                   "_verification_queries.json", "_verified_report.json", "_verified_report.docx")


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")


def _finding(row):
    return str(row.get("reason") or row.get("status") or "UNKNOWN").split(":", 1)[0]


def _asset_summary(original, asset, records, checks, template_count, stem):
    findings = Counter(_finding(row) for row in checks)
    statuses = Counter(row["status"] for row in checks)
    tables = sorted({row["table"] for row in checks if row.get("table")})
    missing = {str(row.get("json_id")) for row in checks
               if row.get("table") in {"AssetProcessing", "AssetListing", "SaleEvent"}
               and row.get("check_category") == "RECORD_EXISTENCE"
               and _finding(row) in {"MISSING_RECORD", "MISSING_DB_RECORD"}}
    houses = {}
    for row in checks:
        if row.get("table") == "Source" and row.get("field") == "source_name":
            resolved = (row.get("foreign_key_check") or {}).get("step_3_resolved_row") or {}
            name = resolved.get("value") or row.get("resolved_value") or row.get("actual_value")
            if name:
                houses[str(row.get("json_id"))] = str(name)
    house_counts = Counter(houses.get(str(record["id"]), "<missing auction house>") for record in records)
    summary = dict(original)
    summary.update(
        asset_type=asset, report_grouping="asset_type", qa_source="GOOGLE_CLOUD_SQL", source_json_available=False,
        total_records=len(records), asset_type_counts={asset: len(records)}, auction_house_counts=dict(house_counts),
        tables_scanned=len(tables), tables_checked=tables, total_checks=len(checks),
        records_found_in_db=len(records) - len(missing), missing_db_records=len(missing),
        passed_checks=statuses.get("PASS", 0), failed_checks=len(checks) - statuses.get("PASS", 0),
        total_fields_checked=len(checks) - findings.get("NOT_MAPPED", 0),
        passed_fields=findings.get("PASS", 0), failed_fields=findings.get("FAIL", 0),
        not_mapped_fields=findings.get("NOT_MAPPED", 0), type_errors=findings.get("TYPE_ERROR", 0),
        missing_records=findings.get("MISSING_RECORD", 0) + findings.get("MISSING_DB_RECORD", 0),
        orphan_foreign_keys=findings.get("ORPHAN_FOREIGN_KEY", 0), duplicate_findings=findings.get("DUPLICATE", 0),
        query_errors=findings.get("QUERY_ERROR", 0), skipped_checks=findings.get("SKIPPED_DEPENDENCY_FAILURE", 0),
        not_verifiable_checks=findings.get("NOT_VERIFIABLE", 0), status_counts=dict(statuses), finding_counts=dict(findings),
        overall_status="PASS" if statuses.get("PASS", 0) == len(checks) else "FAIL",
        failure_reasons=list(dict.fromkeys(str(row.get("message") or row.get("reason")) for row in checks
                                          if row.get("status") != "PASS" and (row.get("message") or row.get("reason")))),
        verification_queries_file=f"{stem}_verification_queries.json", unique_query_templates=template_count,
    )
    for field in ("mapping_status", "value_status", "mapping_assessment", "value_assessment"):
        summary[field + "_counts"] = dict(Counter(row[field] for row in checks if row.get(field)))
    for field, fallback in (("category", "LEGACY_FIELD_CHECK"), ("table", "UNMAPPED"), ("severity", "INFO")):
        key = "check_category" if field == "category" else field
        summary["status_counts_by_" + field] = dict(Counter(row.get(key) or fallback for row in checks))
    return summary


def group_database_report_files(source_dir: Path, stem: str, *, output_dir: Path | None = None) -> dict:
    """Partition saved evidence without querying the database or rewriting checks.

    When grouping in place, retain the original bundle in _combined/ after all
    asset bundles succeed. Record indices and source locators remain unchanged.
    """
    source_dir = source_dir.resolve()
    output_dir = (output_dir or source_dir).resolve()
    if Path(stem).name != stem or not stem:
        raise ValueError("Supply a report filename stem, without a directory.")
    paths = {suffix: source_dir / (stem + suffix) for suffix in REPORT_SUFFIXES}
    rows = _read(paths["_qa_report.json"])
    query_report = _read(paths["_verification_queries.json"])
    verified = _read(paths["_verified_report.json"])
    summary = _read(paths["_summary.json"])
    with paths["_qa_report.csv"].open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        csv_fields = reader.fieldnames
        csv_rows = list(reader)

    assets_by_id = {}
    rows_by_asset = defaultdict(list)
    for row in rows:
        asset = normalize_asset_type(row.get("asset_type"))
        if asset not in SUPPORTED_ASSET_TYPES:
            raise ValueError(f"Cannot group unsupported asset type: {row.get('asset_type')!r}")
        json_id = str(row.get("json_id"))
        if json_id in assets_by_id and assets_by_id[json_id] != asset:
            raise ValueError("Saved query executions contain an ID shared by multiple asset types; cannot split unambiguously.")
        assets_by_id[json_id] = asset
        rows_by_asset[asset].append(row)
    records_by_asset, queries_by_asset, csv_by_asset, query_checks_by_asset = (defaultdict(list) for _ in range(4))
    for record in verified["records"]:
        records_by_asset[assets_by_id[str(record["id"])]].append(record)
    for check in query_report["record_checks"]:
        queries_by_asset[assets_by_id[str(check["json_id"])]].append(check)
    for row in csv_rows:
        csv_by_asset[assets_by_id[str(row["json_id"])]].append(row)
    for check in query_report["checks"]:
        query_checks_by_asset[assets_by_id[str(check["json_id"])]].append(check)
    if len(rows) != len(csv_rows) or len(rows) != len(query_report["checks"]):
        raise ValueError("Saved QA, CSV, and query-check counts disagree; originals were not changed.")

    folders = {asset: output_dir / f"{asset}-report" for asset in rows_by_asset}
    for folder in folders.values():
        if folder.exists():
            raise FileExistsError(f"Report folder already exists: {folder}")
    archive = output_dir / "_combined"
    if source_dir == output_dir:
        for path in paths.values():
            if (archive / path.name).exists():
                raise FileExistsError(f"Original report backup already exists: {archive / path.name}")

    index_entries = []
    for asset, checks in rows_by_asset.items():
        asset_name = SUPPORTED_ASSET_TYPES[asset]
        folder = folders[asset]
        asset_stem = folder.name
        print(f"Assembling {asset_name}: {len(records_by_asset[asset])} listings, {len(checks)} checks...", flush=True)
        folder.mkdir(parents=True)
        references = {row["sql_template_id"] for row in checks if row.get("sql_template_id")}
        references.update(check["query"]["query_id"] for check in queries_by_asset[asset])
        templates = [dict(template, asset_type=asset_name) for template in query_report["query_templates"]
                     if template["query_id"] in references]
        if references != {template["query_id"] for template in templates}:
            raise ValueError(f"Missing SQL template referenced by {asset_name} checks.")
        asset_summary = _asset_summary(summary, asset_name, records_by_asset[asset], checks, len(templates), asset_stem)
        asset_verified = dict(verified, file=f"{asset_name} Database QA", asset_type=asset_name,
                              source_report=verified.get("file"), total_records=len(records_by_asset[asset]),
                              overall_status=asset_summary["overall_status"], records=records_by_asset[asset],
                              auction_house_counts=asset_summary["auction_house_counts"],
                              summary={key: asset_summary[key] for key in ("total_checks", "passed_checks", "failed_checks", "status_counts")})
        asset_queries = dict(query_report, asset_type=asset_name, qa_source="GOOGLE_CLOUD_SQL", source_json_available=False,
                             query_templates=templates, checks=query_checks_by_asset[asset], record_checks=queries_by_asset[asset],
                             summary={key: asset_summary[key] for key in query_report["summary"] if key in asset_summary})
        _write(folder / (asset_stem + "_qa_report.json"), checks)
        _write(folder / (asset_stem + "_summary.json"), asset_summary)
        _write(folder / (asset_stem + "_verification_queries.json"), asset_queries)
        verified_path = folder / (asset_stem + "_verified_report.json")
        _write(verified_path, asset_verified)
        with (folder / (asset_stem + "_qa_report.csv")).open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=csv_fields)
            writer.writeheader()
            writer.writerows(csv_by_asset[asset])
        write_verified_report_docx(folder / (asset_stem + "_verified_report.docx"), verified_path)
        index_entries.append({"asset_type": asset_name, "report_folder": asset_stem,
                              **{key: asset_summary[key] for key in ("total_records", "total_checks", "passed_checks", "failed_checks", "overall_status", "auction_house_counts")}})

    index = {"report_type": "DATABASE_QA_ASSET_INDEX", "overall_status": "FAIL" if any(entry["overall_status"] != "PASS" for entry in index_entries) else "PASS",
             "total_records": sum(entry["total_records"] for entry in index_entries),
             "total_checks": sum(entry["total_checks"] for entry in index_entries), "assets": index_entries}
    if index["total_records"] != len(verified["records"]) or index["total_checks"] != len(rows):
        raise ValueError("Grouped report totals disagree with the original report.")
    if source_dir == output_dir:
        archive.mkdir(exist_ok=True)
        for path in paths.values():
            if path.exists():
                path.rename(archive / path.name)
    _write(output_dir / "run_summary.json", index)
    return index
