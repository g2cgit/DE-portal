import re

from psycopg2 import sql

from .common import ValidatorResult, column_rule_config, make_issue, record_id_expression, table_subset


CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


def validate(conn, schema, rules, qa_run_id, table_filter=None) -> ValidatorResult:
    issues = []
    checks = 0
    errors = []
    for table in table_subset(schema, table_filter).values():
        for column, info in table.columns.items():
            column_rules = column_rule_config(rules, table.name, column)
            configured = column_rules.get("rules", [])
            checks_currency = "currency_code" in configured or column == "currency_code"
            checks_allowed_values = bool(column_rules.get("allowed_values"))
            if not checks_currency and not checks_allowed_values:
                continue
            checks += table.row_count
            try:
                with conn.cursor() as cur:
                    if checks_currency:
                        cur.execute(
                            sql.SQL("SELECT {}, {}::text FROM {} WHERE {} IS NOT NULL").format(
                                record_id_expression(table), sql.Identifier(column), sql.Identifier(table.name), sql.Identifier(column)
                            )
                        )
                        for record_id, actual in cur.fetchall():
                            if not CURRENCY_RE.match(actual):
                                issues.append(
                                    make_issue(
                                        qa_run_id, rules, table.name, column, record_id, "FORMAT-001", "Currency code must be ISO-like",
                                        "FORMAT", "format", actual, "three uppercase letters",
                                        f"{table.name}.{column} is not a three-letter uppercase currency code.",
                                    )
                                )
                    if checks_allowed_values:
                        cur.execute(
                            sql.SQL("SELECT {}, {}::text FROM {} WHERE {} IS NOT NULL AND {}::text <> ALL(%s) LIMIT 500").format(
                                record_id_expression(table),
                                sql.Identifier(column),
                                sql.Identifier(table.name),
                                sql.Identifier(column),
                                sql.Identifier(column),
                            ),
                            (column_rules["allowed_values"],),
                        )
                        for record_id, actual in cur.fetchall():
                            issues.append(
                                make_issue(
                                    qa_run_id, rules, table.name, column, record_id, "FORMAT-002", "Value must match configured controlled vocabulary",
                                    "FORMAT", "format", actual, column_rules["allowed_values"],
                                    f"{table.name}.{column} is not in the configured allowed values.",
                                )
                            )
            except Exception as exc:
                errors.append(f"format {table.name}.{column}: {exc}")
    return ValidatorResult(issues, checks, errors)
