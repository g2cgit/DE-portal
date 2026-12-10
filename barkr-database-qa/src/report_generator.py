import json
from dataclasses import asdict
from pathlib import Path

from .qa_engine import QAExecution


def write_report(report_dir: Path, execution: QAExecution, summary: dict) -> Path:
    report_dir.mkdir(parents=True, exist_ok=True)
    date_folder = execution.started_at.strftime("%Y-%m-%d")
    timestamp = execution.started_at.strftime("%Y-%m-%d_%H-%M-%S")
    run_dir = _create_report_run_dir(report_dir / date_folder, timestamp)
    detailed_path = run_dir / "detailed_report.json"
    summary_path = run_dir / "summary_report.json"
    schema_path = run_dir / "schema.json"
    severity_reference_path = run_dir / "severity_reference.json"
    schema_payload = _schema_payload(execution)
    payload = {
        "qa_run_id": execution.qa_run_id,
        "execution": {
            "started_at": execution.started_at.isoformat(),
            "completed_at": execution.completed_at.isoformat() if execution.completed_at else None,
        },
        "summary": summary,
        "schema_file": str(schema_path),
        "severity_reference_file": str(severity_reference_path) if execution.issues else None,
        "issues": [issue.to_dict() for issue in execution.issues],
    }
    detailed_path.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")
    schema_path.write_text(json.dumps(schema_payload, indent=2, default=str) + "\n", encoding="utf-8")
    if execution.issues:
        severity_reference_path.write_text(json.dumps(_severity_reference_payload(), indent=2) + "\n", encoding="utf-8")

    quick_summary = {
        "qa_run_id": execution.qa_run_id,
        "started_at": execution.started_at.isoformat(),
        "completed_at": execution.completed_at.isoformat() if execution.completed_at else None,
        "status": summary["status"],
        "tables_scanned": summary["tables_scanned"],
        "table_names": sorted(execution.schema.keys()),
        "records_scanned": summary["records_scanned"],
        "checks_executed": summary["checks_executed"],
        "passed": summary["passed"],
        "failed": summary["failed"],
        "warnings": summary["warnings"],
        "errors": summary["errors"],
        "critical": summary["critical"],
        "failed_table_count": len(_failed_table_details(execution)),
        "failed_tables": _failed_table_details(execution),
        "detailed_report": str(detailed_path),
        "schema_file": str(schema_path),
        "severity_reference_file": str(severity_reference_path) if execution.issues else None,
    }
    summary_path.write_text(json.dumps(quick_summary, indent=2) + "\n", encoding="utf-8")
    return detailed_path


def _create_report_run_dir(report_dir: Path, timestamp: str) -> Path:
    report_dir.mkdir(parents=True, exist_ok=True)
    run_dir = report_dir / timestamp
    suffix = 1
    while run_dir.exists():
        run_dir = report_dir / f"{timestamp}_{suffix}"
        suffix += 1
    run_dir.mkdir(parents=True)
    return run_dir


def _schema_payload(execution: QAExecution) -> dict:
    return {
        table.name: {
            "row_count": table.row_count,
            "columns": {
                column.name: {
                    "data_type": column.data_type,
                    "nullable": column.nullable,
                    "max_length": column.max_length,
                }
                for column in table.columns.values()
            },
            "primary_keys": table.primary_keys,
            "foreign_keys": [asdict(fk) for fk in table.foreign_keys],
            "unique_constraints": table.unique_constraints,
        }
        for table in execution.schema.values()
    }


def _failed_table_details(execution: QAExecution) -> list[dict]:
    by_table: dict[str, dict] = {}
    for issue in execution.issues:
        detail = by_table.setdefault(
            issue.table_name,
            {
                "table_name": issue.table_name,
                "issue_count": 0,
                "critical": 0,
                "errors": 0,
                "warnings": 0,
                "rules_failed": [],
            },
        )
        detail["issue_count"] += 1
        if issue.severity == "CRITICAL":
            detail["critical"] += 1
        elif issue.severity == "ERROR":
            detail["errors"] += 1
        elif issue.severity == "WARNING":
            detail["warnings"] += 1
        if issue.rule_id not in detail["rules_failed"]:
            detail["rules_failed"].append(issue.rule_id)
    return sorted(by_table.values(), key=lambda item: item["table_name"])


def _severity_reference_payload() -> dict:
    return {
        "CRITICAL": {
            "meaning": "Database integrity problem",
            "description": "Use when database structure or relationships are seriously broken.",
            "examples": [
                "Foreign key points to a missing parent record",
                "Primary key is missing",
                "Duplicate primary key exists",
                "Required parent table is missing",
            ],
        },
        "ERROR": {
            "meaning": "Definite data-quality failure",
            "description": "Use when a record violates an important validation rule but the database is still structurally usable.",
            "examples": [
                "Negative price",
                "Invalid URL",
                "Low estimate greater than high estimate",
                "Future artwork year",
                "Required field is empty",
            ],
        },
        "WARNING": {
            "meaning": "Possible quality issue / review needed",
            "description": "Use when data may be suspicious, incomplete, or worth review but may still be acceptable.",
            "examples": [
                "Optional text field is blank",
                "Potential duplicate artist",
                "Missing optional provenance",
                "Unusually high value",
                "Nullable field has no data",
            ],
        },
    }
