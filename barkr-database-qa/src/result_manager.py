from datetime import datetime, timezone
from uuid import uuid4

from psycopg2 import sql

from .models import QAIssue


def ensure_result_tables(conn) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS qa_runs (
                qa_run_id UUID PRIMARY KEY,
                started_at TIMESTAMP WITH TIME ZONE NOT NULL,
                completed_at TIMESTAMP WITH TIME ZONE,
                status VARCHAR(20) NOT NULL,
                total_tables INTEGER NOT NULL DEFAULT 0,
                total_records BIGINT NOT NULL DEFAULT 0,
                total_checks BIGINT NOT NULL DEFAULT 0,
                passed_checks BIGINT NOT NULL DEFAULT 0,
                failed_checks BIGINT NOT NULL DEFAULT 0,
                warning_count BIGINT NOT NULL DEFAULT 0,
                error_count BIGINT NOT NULL DEFAULT 0,
                critical_count BIGINT NOT NULL DEFAULT 0
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS qa_results (
                qa_result_id UUID PRIMARY KEY,
                qa_run_id UUID NOT NULL REFERENCES qa_runs(qa_run_id) ON DELETE CASCADE,
                table_name VARCHAR(255),
                column_name VARCHAR(255),
                record_id TEXT,
                lot_url TEXT,
                rule_id VARCHAR(100) NOT NULL,
                rule_name VARCHAR(255) NOT NULL,
                category VARCHAR(100) NOT NULL,
                severity VARCHAR(20) NOT NULL,
                status VARCHAR(20) NOT NULL,
                actual_value TEXT,
                expected_value TEXT,
                message TEXT,
                source_text TEXT,
                raw_source_text TEXT,
                normalized_source_text TEXT,
                source_section TEXT,
                source_location TEXT,
                normalized_database_value TEXT,
                normalized_website_value TEXT,
                comparison_method TEXT,
                confidence VARCHAR(20),
                database_value TEXT,
                source_value TEXT,
                source_evidence TEXT,
                created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW()
            )
            """
        )
        cur.execute("ALTER TABLE qa_results ADD COLUMN IF NOT EXISTS lot_url TEXT")
        cur.execute("ALTER TABLE qa_results ADD COLUMN IF NOT EXISTS source_text TEXT")
        cur.execute("ALTER TABLE qa_results ADD COLUMN IF NOT EXISTS raw_source_text TEXT")
        cur.execute("ALTER TABLE qa_results ADD COLUMN IF NOT EXISTS normalized_source_text TEXT")
        cur.execute("ALTER TABLE qa_results ADD COLUMN IF NOT EXISTS source_section TEXT")
        cur.execute("ALTER TABLE qa_results ADD COLUMN IF NOT EXISTS source_location TEXT")
        cur.execute("ALTER TABLE qa_results ADD COLUMN IF NOT EXISTS normalized_database_value TEXT")
        cur.execute("ALTER TABLE qa_results ADD COLUMN IF NOT EXISTS normalized_website_value TEXT")
        cur.execute("ALTER TABLE qa_results ADD COLUMN IF NOT EXISTS comparison_method TEXT")
        cur.execute("ALTER TABLE qa_results ADD COLUMN IF NOT EXISTS confidence VARCHAR(20)")
        cur.execute("ALTER TABLE qa_results ADD COLUMN IF NOT EXISTS database_value TEXT")
        cur.execute("ALTER TABLE qa_results ADD COLUMN IF NOT EXISTS source_value TEXT")
        cur.execute("ALTER TABLE qa_results ADD COLUMN IF NOT EXISTS source_evidence TEXT")


def create_run(conn, qa_run_id: str, started_at: datetime) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO qa_runs (qa_run_id, started_at, status)
            VALUES (%s, %s, %s)
            """,
            (qa_run_id, started_at, "RUNNING"),
        )


def store_results(conn, issues: list[QAIssue]) -> None:
    if not issues:
        return
    with conn.cursor() as cur:
        for issue in issues:
            cur.execute(
                """
                INSERT INTO qa_results (
                    qa_result_id, qa_run_id, table_name, column_name, record_id,
                    lot_url, rule_id, rule_name, category, severity, status,
                    actual_value, expected_value, message, source_text, raw_source_text,
                    normalized_source_text, source_section, source_location,
                    normalized_database_value, normalized_website_value,
                    comparison_method, confidence, database_value, source_value,
                    source_evidence, created_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    str(uuid4()),
                    issue.qa_run_id,
                    issue.table_name,
                    issue.column_name,
                    issue.record_id,
                    issue.lot_url,
                    issue.rule_id,
                    issue.rule_name,
                    issue.category,
                    issue.severity,
                    issue.status,
                    _as_text(issue.actual_value),
                    _as_text(issue.expected_value),
                    issue.message,
                    _as_text(issue.source_text),
                    _as_text(issue.raw_source_text),
                    _as_text(issue.normalized_source_text),
                    issue.source_section,
                    issue.source_location,
                    _as_text(issue.normalized_database_value),
                    _as_text(issue.normalized_website_value),
                    issue.comparison_method,
                    issue.confidence,
                    _as_text(issue.database_value),
                    _as_text(issue.source_value),
                    _as_text(issue.source_evidence),
                    issue.timestamp,
                ),
            )


def complete_run(conn, qa_run_id: str, completed_at: datetime, summary: dict) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE qa_runs
            SET completed_at = %s,
                status = %s,
                total_tables = %s,
                total_records = %s,
                total_checks = %s,
                passed_checks = %s,
                failed_checks = %s,
                warning_count = %s,
                error_count = %s,
                critical_count = %s
            WHERE qa_run_id = %s
            """,
            (
                completed_at,
                summary["status"],
                summary["tables_scanned"],
                summary["records_scanned"],
                summary["checks_executed"],
                summary["passed"],
                summary["failed"],
                summary["warnings"],
                summary["errors"],
                summary["critical"],
                qa_run_id,
            ),
        )


def source_select_sql(table_name: str, columns: list[str]):
    return sql.SQL("SELECT {} FROM {}").format(
        sql.SQL(", ").join(sql.Identifier(column) for column in columns),
        sql.Identifier(table_name),
    )


def _as_text(value) -> str | None:
    if value is None:
        return None
    return str(value)
