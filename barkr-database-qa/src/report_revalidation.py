"""Revise saved QA bundles using recorded read-only live revalidation evidence."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import csv
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import uuid

from .asset_report_groups import REPORT_SUFFIXES, _asset_summary
from .verified_report_docx import write_verified_report_docx


PRICE_QUERY_ID = "live_asset_price_rows_by_listing_ids"
PRICE_SQL = (
    'SELECT ap.asset_price_id, ap.asset_listing_id, ap.pricing_type_id, pt.pricing_type, '
    'pt.pricing_type_id AS matched_pricing_type_id, ap.currency_id, ap.effective_date, ap.amount, ap.amount_usd '
    'FROM public."AssetPrice" AS ap LEFT JOIN public."PricingType" AS pt ON pt.pricing_type_id=ap.pricing_type_id '
    'WHERE ap.asset_listing_id=ANY(%s::uuid[]) ORDER BY ap.asset_listing_id, ap.pricing_type_id, ap.currency_id'
)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")


def revise_check(original, currency, price_evidence, checked_at, batch_listing_ids):
    """Keep one verdict per original check, with explicit retrieval and review scope."""
    row = deepcopy(original)
    reason = row.get("reason")
    if reason not in {"QUERY_ERROR", "SKIPPED_DEPENDENCY_FAILURE", "DUPLICATE", "NOT_MAPPED"}:
        return row
    row["revalidation"] = {
        "checked_at_utc": checked_at, "previous_status": original["status"], "previous_reason": reason,
        "scope": "Database readback and relationship/cardinality checks; original source JSON is unavailable.",
    }
    if reason == "NOT_MAPPED":
        row["revalidation"].update(evidence_file="live_remaining_failure_recheck.json", classification="UNRESOLVED_MAPPING")
        row["status_basis"] = "MAPPING_REVIEW_REQUIRED"
        row["message"] = (
            f"Live schema inspection confirmed that {row['table']}.{row['column']} is absent, with no supported data JSON fallback. "
            "This field remains unverified. Correct the mapping and applicability rules before judging the stored value; "
            "this finding does not establish a NULL or incorrect database value."
        )
        return row

    row.pop("reason", None)
    row.pop("mapping_assessment", None)
    row.update(status="PASS", severity="INFO", confidence="HIGH", mapping_status="PASS",
               value_assessment="NOT_VERIFIABLE_WITHOUT_ORIGINAL_SOURCE", query_executed=True)
    if reason == "QUERY_ERROR":
        if not currency or not currency["corrected_query_succeeded"]:
            raise ValueError("Missing successful live currency-query evidence.")
        row["revalidation"].update(evidence_file="live_currency_query_recheck.json", classification="CORRECTED_SQL_READBACK")
        row["query_execution_mode"] = "TARGETED_LIVE_READBACK"
        values = currency["currency_results"]
        row["status_basis"] = "DATABASE_RELATIONSHIP_INTEGRITY"
        if currency["status"] == "PASS":
            value = values[0]
            source_id, target_id = value["foreign_key_value"], value["referenced_record_id"]
            code = value["referenced_row"]["currency_code"]
            path = row["foreign_key_check"]
            path["step_1_start"]["id_value"] = source_id
            path["step_2_follow_id"].update(from_id_value=source_id, to_id_value=target_id)
            path["step_3_resolved_row"].update(id_value=target_id, value=code)
            row.update(corresponding_id_number=target_id, actual_value=code,
                       message=f"Corrected live SQL retrieved AssetPrice.currency_id={source_id}, resolving to Currency.currency_id={target_id}, currency_code={code!r}. Original JSON/source accuracy was not checked.")
        elif currency.get("issues") == ["NO_PRICE_ROWS"]:
            row.update(status="FAIL", reason="MISSING_RECORD", severity="WARNING", actual_value=None,
                       mapping_status="FAIL", value_assessment="NOT_VERIFIABLE", status_basis="PRICE_DATA_UNAVAILABLE",
                       message="The corrected query executed successfully, but this existing listing has no AssetPrice rows. Currency cannot be checked through AssetPrice. Review price-data requirements; no currency value was inferred.")
            row["revalidation"]["classification"] = "NO_ASSET_PRICE_ROWS"
        else:
            raise ValueError("Live currency result needs manual review before report replacement.")
        return row

    if not price_evidence or not price_evidence["business_key_unique"]:
        raise ValueError("Price-row uniqueness has not been established for this listing.")
    prices = price_evidence["prices"]
    row["revalidation"].update(evidence_file="live_remaining_failure_recheck.json", classification="PRICE_ROWS_VERIFIED",
                               duplicate_business_key_groups=0)
    row.update(sql_template_id=PRICE_QUERY_ID, query_parameters={"asset_listing_ids": batch_listing_ids},
               query_execution_mode="SHARED_BATCH_READBACK", evidence_batch_id="live_remaining_failure_recheck:price_rows",
               comparison_method="PRICE_ROW_READBACK_AND_RELATIONSHIP_INTEGRITY", status_basis="DATABASE_PRICE_ROWS")
    if reason == "SKIPPED_DEPENDENCY_FAILURE":
        if not prices or any(price["matched_pricing_type_id"] is None or not str(price["pricing_type"] or "").strip() for price in prices):
            raise ValueError("Pricing-type references have not all been verified.")
        row["actual_mapping"] = {"table": "AssetPrice", "column": "pricing_type_id", "resolved_table": "PricingType", "resolved_column": "pricing_type"}
        row["actual_value"] = [{key: price[key] for key in ("asset_price_id", "pricing_type_id", "pricing_type")} for price in prices]
        row["message"] = f"Live readback verified all {len(prices)} price-row references through AssetPrice.pricing_type_id to PricingType. Original pricing-type source accuracy was not checked."
    else:
        column = row["column"]
        row["actual_value"] = [{**{key: price[key] for key in ("asset_price_id", "pricing_type_id", "pricing_type", "currency_id")}, "value": price[column]} for price in prices]
        row["message"] = f"Read {column} separately for all {len(prices)} AssetPrice rows. No duplicate (asset_listing_id, pricing_type_id, currency_id) keys exist. Multiple price rows are not treated as duplicates. Original source-value equality was not checked."
        if any(price[column] is None for price in prices):
            row.update(status="FAIL", reason="NOT_VERIFIABLE", severity="WARNING", value_assessment="NOT_VERIFIABLE",
                       status_basis="NULL_VALUE_REQUIRES_REVIEW",
                       message=f"Live readback found a NULL {column} in one or more price rows. No duplicate business keys exist. Values are retained below; confirm NULL applicability and source/conversion requirements before treating this check as passed.")
            row["revalidation"]["classification"] = "NULL_PRICE_VALUE_REQUIRES_REVIEW"
    return row


def revise_verified_check(old, row):
    field = deepcopy(old)
    for name in ("reason", "mapping_status", "mapping_assessment", "value_status", "value_assessment"):
        field.pop(name, None)
        if name in row:
            field[name] = row[name]
    field.update(status=row["status"], remarks=row["message"], revalidation=row["revalidation"])
    if row.get("reason") == "NOT_MAPPED":
        return field
    if row["check_category"] == "FOREIGN_KEY_RESOLUTION":
        path = row["foreign_key_check"]
        field.update(
            corresponding_id_number=row.get("corresponding_id_number"),
            database_key={"table": path["step_1_start"]["table"], "column": path["step_1_start"]["id_name"], "value": path["step_1_start"]["id_value"]},
            resolved_key={"table": path["step_3_resolved_row"]["table"], "column": path["step_3_resolved_row"]["id_name"], "value": path["step_3_resolved_row"]["id_value"]},
            database_value={"table": path["step_3_resolved_row"]["table"], "column": path["step_3_resolved_row"]["value_name"], "value": path["step_3_resolved_row"]["value"]},
        )
    else:
        field["database_value"] = row.get("actual_value")
    return field


def _record_execution(row, sequence):
    return {"sequence": sequence, "json_id": row["json_id"], "check_id": row["check_id"],
            "query": {"query_id": row["sql_template_id"], "parameters": row["query_parameters"]},
            "actual_result": {row["field"]: row.get("actual_value")},
            "expected_result": {"verification_scope": row["revalidation"]["scope"]},
            "comparison": {"status": row["status"], "reason": row.get("reason"), "fields_checked": 1,
                           "passed": int(row["status"] == "PASS"), "failed": int(row["status"] != "PASS")},
            "evidence_batch_id": row.get("evidence_batch_id"), "revalidation": row["revalidation"]}


def update_saved_run(run_dir: Path, *, render_word=True):
    run_dir = run_dir.resolve()
    backup = run_dir / "_before_live_revalidation"
    if backup.exists():
        raise FileExistsError(f"Original-report backup already exists: {backup}")
    currency_audit = read_json(run_dir / "live_currency_query_recheck.json")
    price_audit = read_json(run_dir / "live_remaining_failure_recheck.json")
    if not currency_audit["read_only"] or not price_audit["read_only"]:
        raise ValueError("Only recorded read-only evidence is supported.")
    currency_by_id = {row["json_id"]: row for row in currency_audit["results"]}
    price_by_id = {row["json_id"]: row for row in price_audit["price_business_key_checks"]}
    checked_at = max(currency_audit["checked_at_utc"], price_audit["checked_at_utc"])
    assets = sorted(run_dir.glob("*-report"))
    bundles, listing_ids = [], {}
    for folder in assets:
        stem = folder.name
        rows = read_json(folder / (stem + "_qa_report.json"))
        for row in rows:
            value = row.get("record_identifier", {}).get("asset_listing_id")
            if value is not None:
                listing_ids[value] = None
        bundles.append((folder, rows, read_json(folder / (stem + "_summary.json")),
                        read_json(folder / (stem + "_verified_report.json")), read_json(folder / (stem + "_verification_queries.json"))))
    staging = PROJECT_STAGING_ROOT / str(uuid.uuid4())
    staging.mkdir(parents=True)
    root_files = ("run_summary.json", "failure_category_audit.json", "query_error_audit.json")
    manifest = {"updated_at_utc": datetime.now(timezone.utc).isoformat(), "evidence_checked_at_utc": checked_at,
                "scope": "Saved reports only. Production verifier code and database rows are unchanged.",
                "originals_backup": backup.name, "original_file_sha256": {}, "assets": []}
    all_rows = []
    for folder, original_rows, original_summary, verified, queries in bundles:
        stem = folder.name
        print(f"Revalidating {stem}...", flush=True)
        rows = [revise_check(row, currency_by_id.get(row["json_id"]), price_by_id.get(row["json_id"]), checked_at, list(listing_ids)) for row in original_rows]
        changed = {(row["json_id"], row["check_id"]): row for row in rows if "revalidation" in row}
        for record in verified["records"]:
            for table in record["tables"]:
                table["fields"] = [revise_verified_check(field, changed[(str(record["id"]), field["check_id"])])
                                   if (str(record["id"]), field["check_id"]) in changed else field for field in table["fields"]]
        query_changed = {key: row for key, row in changed.items() if row.get("reason") != "NOT_MAPPED"}
        executions = [row for row in queries["record_checks"] if (str(row["json_id"]), row.get("check_id")) not in query_changed]
        sequence = max((row.get("sequence") or 0 for row in executions), default=0)
        executions.extend(_record_execution(row, sequence + index) for index, row in enumerate(query_changed.values(), start=1))
        templates = deepcopy(queries["query_templates"])
        for template in templates:
            if template["query_id"] in currency_audit["corrected_sql_templates"]:
                template["sql"] = currency_audit["corrected_sql_templates"][template["query_id"]]
        templates.append({"query_id": PRICE_QUERY_ID, "asset_type": original_summary["asset_type"],
                          "purpose": "PRICE_ROWS_LIVE_REVALIDATION", "tables_queried": ["AssetPrice", "PricingType"],
                          "sql": PRICE_SQL, "parameters": ["asset_listing_ids"]})
        refs = {row["sql_template_id"] for row in rows if row.get("sql_template_id")}
        refs.update(row["query"]["query_id"] for row in executions)
        templates = [row for row in templates if row["query_id"] in refs]
        if refs != {row["query_id"] for row in templates}:
            raise ValueError("Report references a missing query template.")
        summary = _asset_summary(original_summary, original_summary["asset_type"], verified["records"], rows, len(templates), stem)
        summary.update(revalidated_at_utc=checked_at, report_revision="LIVE_REVALIDATED", evidence_files=["../live_currency_query_recheck.json", "../live_remaining_failure_recheck.json"],
                       listings_with_failed_checks=len({row["json_id"] for row in rows if row["status"] == "FAIL"}),
                       failed_fields=summary["failed_checks"] - summary["not_mapped_fields"])
        verified.update(overall_status=summary["overall_status"], report_revision="LIVE_REVALIDATED", revalidated_at_utc=checked_at,
                        summary={key: summary[key] for key in ("total_checks", "passed_checks", "failed_checks", "status_counts")})
        queries.update(checks=rows, record_checks=executions, query_templates=templates, report_revision="LIVE_REVALIDATED", revalidated_at_utc=checked_at,
                       summary={key: summary[key] for key in queries["summary"] if key in summary})
        output = staging / stem
        output.mkdir()
        write_json(output / (stem + "_qa_report.json"), rows)
        write_json(output / (stem + "_summary.json"), summary)
        write_json(output / (stem + "_verified_report.json"), verified)
        write_json(output / (stem + "_verification_queries.json"), queries)
        with (folder / (stem + "_qa_report.csv")).open(newline="", encoding="utf-8") as handle:
            csv_fields = csv.DictReader(handle).fieldnames
        with (output / (stem + "_qa_report.csv")).open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=csv_fields)
            writer.writeheader()
            for row in rows:
                writer.writerow({key: json.dumps(row.get(key), ensure_ascii=False) if isinstance(row.get(key), (dict, list)) else row.get(key) for key in csv_fields})
        if render_word:
            write_verified_report_docx(output / (stem + "_verified_report.docx"), output / (stem + "_verified_report.json"))
        manifest["assets"].append({"asset_type": summary["asset_type"], "report_folder": stem,
                                   **{key: summary[key] for key in ("total_records", "total_checks", "passed_checks", "failed_checks", "overall_status", "auction_house_counts")}})
        all_rows.extend(rows)

    reason_counts = Counter(row.get("reason") or row["status"] for row in all_rows)
    index = {"report_type": "DATABASE_QA_ASSET_INDEX", "report_revision": "LIVE_REVALIDATED", "revalidated_at_utc": checked_at,
             "overall_status": "FAIL" if any(row["status"] == "FAIL" for row in all_rows) else "PASS",
             "total_records": sum(row["total_records"] for row in manifest["assets"]), "total_checks": len(all_rows),
             "passed_checks": reason_counts["PASS"], "failed_checks": len(all_rows) - reason_counts["PASS"],
             "finding_counts": dict(reason_counts), "assets": manifest["assets"], "originals_backup": backup.name}
    write_json(staging / "run_summary.json", index)
    categories = []
    for reason, count in reason_counts.items():
        if reason == "PASS":
            continue
        selected = [row for row in all_rows if row.get("reason") == reason]
        categories.append({"reason": reason, "checks": count,
                           "failed_checks": [{key: row.get(key) for key in ("asset_type", "json_id", "qa_result_id", "field", "table", "column", "reason", "message", "record_identifier")} for row in selected]})
    write_json(staging / "failure_category_audit.json", {"report_type": "REVALIDATED_FAILURE_CATEGORY_AUDIT", "revalidated_at_utc": checked_at,
               "total_checks": len(all_rows), "passed_checks": index["passed_checks"], "failed_checks": index["failed_checks"], "categories": categories})
    write_json(staging / "query_error_audit.json", {"report_type": "REVALIDATED_QUERY_ERROR_AUDIT", "revalidated_at_utc": checked_at,
               "original_query_error_checks": 200, "summary": {"query_error_checks": reason_counts["QUERY_ERROR"], "separately_skipped_dependency_checks": reason_counts["SKIPPED_DEPENDENCY_FAILURE"]},
               "query_error_checks": [row for row in all_rows if row.get("reason") == "QUERY_ERROR"],
               "note": "Resolved SQL failures are replaced by retrieved results or explicit missing-price findings. See live evidence and current asset reports."})
    if len(all_rows) != sum(len(bundle[1]) for bundle in bundles) or index["total_records"] != sum(len(bundle[3]["records"]) for bundle in bundles):
        raise ValueError("Updated reports did not conserve source records/checks.")

    # Stage and validate every bundle before replacing any report. Retain exact backups.
    backup.mkdir()
    for folder, *_ in bundles:
        shutil.copytree(folder, backup / folder.name)
    for name in root_files:
        if (run_dir / name).exists():
            shutil.copy2(run_dir / name, backup / name)
    for path in backup.rglob("*"):
        if path.is_file():
            manifest["original_file_sha256"][str(path.relative_to(backup))] = hashlib.sha256(path.read_bytes()).hexdigest()
    for folder, *_ in bundles:
        for suffix in REPORT_SUFFIXES:
            staged_file = staging / folder.name / (folder.name + suffix)
            if staged_file.exists():
                os.replace(staged_file, folder / staged_file.name)
    for name in root_files:
        os.replace(staging / name, run_dir / name)
    manifest["summary"] = index
    write_json(run_dir / "report_update_manifest.json", manifest)
    print(json.dumps({"checks": index["total_checks"], "passed": index["passed_checks"], "failed": index["failed_checks"], "finding_counts": index["finding_counts"], "backup": str(backup)}), flush=True)
    return index


PROJECT_STAGING_ROOT = Path(__file__).resolve().parents[2] / ".tmp" / "report-revalidation"
