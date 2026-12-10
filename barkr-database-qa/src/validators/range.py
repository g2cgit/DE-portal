from datetime import datetime

from psycopg2 import sql

from .common import ValidatorResult, column_rule_config, make_issue, record_id_expression, table_subset


NUMERIC_TYPES = {"integer", "bigint", "numeric", "double precision"}


def validate(conn, schema, rules, qa_run_id, table_filter=None) -> ValidatorResult:
    issues = []
    checks = 0
    errors = []
    current_year = datetime.now().year
    for table in table_subset(schema, table_filter).values():
        for column, info in table.columns.items():
            if info.data_type not in NUMERIC_TYPES:
                continue
            checks += table.row_count
            try:
                if _needs_non_negative(rules, table.name, column):
                    issues.extend(_find_condition(conn, qa_run_id, rules, table, column, sql.SQL("{} < 0").format(sql.Identifier(column)), "RANGE-001", "Numeric value must be non-negative", ">= 0"))
                if _needs_positive(rules, table.name, column):
                    issues.extend(_find_condition(conn, qa_run_id, rules, table, column, sql.SQL("{} IS NOT NULL AND {} <= 0").format(sql.Identifier(column), sql.Identifier(column)), "RANGE-003", "Numeric value must be positive", "> 0"))
                if "year" in column.lower() or column in {"artist_birth", "artist_death"}:
                    condition = sql.SQL("{} IS NOT NULL AND ({} < 1000 OR {} > %s)").format(sql.Identifier(column), sql.Identifier(column), sql.Identifier(column))
                    with conn.cursor() as cur:
                        cur.execute(
                            sql.SQL("SELECT {}, {}::text FROM {} WHERE ").format(
                                record_id_expression(table), sql.Identifier(column), sql.Identifier(table.name)
                            ) + condition,
                            (current_year,),
                        )
                        for record_id, actual in cur.fetchall():
                            issues.append(
                                make_issue(
                                    qa_run_id, rules, table.name, column, record_id, "RANGE-002", "Year must be realistic",
                                    "RANGE", "range", actual, f"1000..{current_year}",
                                    f"{table.name}.{column} is outside the configured realistic year range.",
                                )
                            )
            except Exception as exc:
                errors.append(f"range {table.name}.{column}: {exc}")
    return ValidatorResult(issues, checks, errors)


def _needs_non_negative(rules, table_name, column_name) -> bool:
    configured = column_rule_config(rules, table_name, column_name).get("rules", [])
    name = column_name.lower()
    return "non_negative" in configured or any(token in name for token in ["price", "estimate", "count", "total", "mileage", "range", "capacity", "landings", "memory_gb"])


def _needs_positive(rules, table_name, column_name) -> bool:
    configured = column_rule_config(rules, table_name, column_name).get("rules", [])
    return "positive" in configured


def _find_condition(conn, qa_run_id, rules, table, column, condition, rule_id, rule_name, expected):
    issues = []
    with conn.cursor() as cur:
        cur.execute(
            sql.SQL("SELECT {}, {}::text FROM {} WHERE ").format(
                record_id_expression(table), sql.Identifier(column), sql.Identifier(table.name)
            ) + condition
        )
        for record_id, actual in cur.fetchall():
            issues.append(
                make_issue(
                    qa_run_id, rules, table.name, column, record_id, rule_id, rule_name,
                    "RANGE", "range", actual, expected,
                    f"{table.name}.{column} violates range rule {expected}.",
                )
            )
    return issues
