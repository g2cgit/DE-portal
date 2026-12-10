from dataclasses import dataclass
from datetime import datetime, timezone
from importlib import import_module
from typing import Any

from psycopg2 import sql

from .models import QAIssue, new_run_id
from .rule_loader import is_enabled
from .schema_inspector import inspect_schema
from .validators.common import record_id_expression


VALIDATORS = {
    "required_fields": ("required_field", "required_fields"),
    "datatype_validation": ("datatype", "datatype_validation"),
    "null_validation": ("null_empty", "null_validation"),
    "format_validation": ("format", "format_validation"),
    "range_validation": ("range", "range_validation"),
    "consistency_validation": ("consistency", "consistency_validation"),
    "foreign_key_validation": ("foreign_key", "foreign_key_validation"),
    "primary_key_validation": ("uniqueness", "primary_key_validation"),
    "duplicate_detection": ("duplicate", "duplicate_detection"),
    "url_validation": ("url", "url_validation"),
    "source_url_validation": ("source_url", "source_url_validation"),
    "usd_pair_validation": ("usd_pair", "usd_pair_validation"),
}


@dataclass
class QAExecution:
    qa_run_id: str
    started_at: datetime
    completed_at: datetime | None
    schema: dict
    issues: list[QAIssue]
    checks_executed: int
    validator_errors: list[str]
    validators_run: list[str]


def run_qa(conn, rules: dict[str, Any], table_filter: set[str] | None = None, rule_filter: str | None = None, logger=None) -> QAExecution:
    started_at = datetime.now(timezone.utc)
    qa_run_id = new_run_id()
    schema = inspect_schema(conn)
    if table_filter:
        missing_tables = sorted(table for table in table_filter if table not in schema)
        if missing_tables:
            raise ValueError(f"Table not found in source schema: {', '.join(missing_tables)}")
        schema = {name: table for name, table in schema.items() if name in table_filter}

    issues: list[QAIssue] = []
    checks = 0
    validator_errors = []
    validators_run = []

    for cli_rule, (module_name, config_key) in VALIDATORS.items():
        if rule_filter and rule_filter not in {cli_rule, module_name, config_key}:
            continue
        if not rule_filter and not is_enabled(rules, config_key):
            continue
        try:
            module = import_module(f"src.validators.{module_name}")
            result = module.validate(conn, schema, rules, qa_run_id, table_filter)
            issues.extend(result.issues)
            checks += result.checks
            validator_errors.extend(result.errors)
            validators_run.append(cli_rule)
            if logger:
                logger.info("Validator completed: %s | checks=%s issues=%s errors=%s", cli_rule, result.checks, len(result.issues), len(result.errors))
        except Exception as exc:
            message = f"{cli_rule}: {exc}"
            validator_errors.append(message)
            if logger:
                logger.exception("Validator failed: %s", cli_rule)

    _attach_issue_lot_urls(conn, schema, issues, validator_errors, logger)

    return QAExecution(
        qa_run_id=qa_run_id,
        started_at=started_at,
        completed_at=datetime.now(timezone.utc),
        schema=schema,
        issues=issues,
        checks_executed=checks,
        validator_errors=validator_errors,
        validators_run=validators_run,
    )


def build_summary(execution: QAExecution, rules: dict[str, Any]) -> dict[str, Any]:
    warning_count = sum(1 for issue in execution.issues if issue.severity == "WARNING")
    error_count = sum(1 for issue in execution.issues if issue.severity == "ERROR")
    critical_count = sum(1 for issue in execution.issues if issue.severity == "CRITICAL")
    failed = len(execution.issues)
    passed = max(execution.checks_executed - failed, 0)
    status = determine_status(critical_count, error_count, warning_count, rules)
    return {
        "status": status,
        "tables_scanned": len(execution.schema),
        "records_scanned": sum(table.row_count for table in execution.schema.values()),
        "checks_executed": execution.checks_executed,
        "passed": passed,
        "failed": failed,
        "warnings": warning_count,
        "errors": error_count,
        "critical": critical_count,
        "validators_run": execution.validators_run,
        "validator_errors": execution.validator_errors,
    }


def determine_status(critical_count: int, error_count: int, warning_count: int, rules: dict[str, Any]) -> str:
    policy = rules.get("status_policy", {})
    if policy.get("critical_if_any_critical", True) and critical_count:
        return "CRITICAL"
    if policy.get("fail_if_any_error", True) and error_count:
        return "FAIL"
    if policy.get("warning_if_any_warning", True) and warning_count:
        return "WARNING"
    return "PASS"


def _attach_issue_lot_urls(conn, schema: dict, issues: list[QAIssue], validator_errors: list[str], logger=None) -> None:
    if not issues:
        return

    issues_by_table: dict[str, list[QAIssue]] = {}
    for issue in issues:
        if issue.record_id and not issue.lot_url:
            issues_by_table.setdefault(issue.table_name, []).append(issue)

    for table_name, table_issues in issues_by_table.items():
        table = schema.get(table_name)
        if not table or "lot_url" not in table.columns or not table.primary_keys:
            continue
        try:
            lot_urls = _fetch_lot_urls_by_record_id(conn, table)
        except Exception as exc:
            message = f"lot_url enrichment {table_name}: {exc}"
            validator_errors.append(message)
            if logger:
                logger.exception("Unable to attach lot_url to QA issues for table: %s", table_name)
            continue
        for issue in table_issues:
            issue.lot_url = lot_urls.get(issue.record_id)


def _fetch_lot_urls_by_record_id(conn, table) -> dict[str, str]:
    selected_columns = [record_id_expression(table), sql.Identifier("lot_url")]
    query = sql.SQL("SELECT {} FROM {} WHERE lot_url IS NOT NULL AND BTRIM(lot_url::text) <> ''").format(
        sql.SQL(", ").join(selected_columns),
        sql.Identifier(table.name),
    )

    lot_urls = {}
    with conn.cursor() as cur:
        cur.execute(query)
        for row in cur.fetchall():
            lot_urls[str(row[0])] = row[-1]
    return lot_urls
