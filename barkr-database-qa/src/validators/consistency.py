from psycopg2 import sql

from .common import ValidatorResult, make_issue, record_id_expression, table_subset


OPERATORS = {"<=", ">=", "=", "<", ">"}


def validate(conn, schema, rules, qa_run_id, table_filter=None) -> ValidatorResult:
    issues = []
    checks = 0
    errors = []
    for table in table_subset(schema, table_filter).values():
        for rule in rules.get("table_rules", {}).get(table.name, {}).get("_consistency", []):
            left = rule["left_column"]
            right = rule["right_column"]
            operator = rule.get("operator", "<=")
            if left not in table.columns or right not in table.columns or operator not in OPERATORS:
                continue
            checks += table.row_count
            try:
                with conn.cursor() as cur:
                    condition = sql.SQL("NOT ({} {} {})").format(sql.Identifier(left), sql.SQL(operator), sql.Identifier(right))
                    cur.execute(
                        sql.SQL("SELECT {}, {}::text, {}::text FROM {} WHERE {} IS NOT NULL AND {} IS NOT NULL AND ").format(
                            record_id_expression(table),
                            sql.Identifier(left),
                            sql.Identifier(right),
                            sql.Identifier(table.name),
                            sql.Identifier(left),
                            sql.Identifier(right),
                        ) + condition
                    )
                    for record_id, left_value, right_value in cur.fetchall():
                        issues.append(
                            make_issue(
                                qa_run_id, rules, table.name, left, record_id, rule.get("rule_id", "CONSIST-001"),
                                rule.get("rule_name", "Configured consistency rule"), "CONSISTENCY", "consistency",
                                left_value, f"{operator} {right} ({right_value})",
                                f"{table.name}.{left} failed configured consistency check against {right}.",
                            )
                        )
            except Exception as exc:
                errors.append(f"consistency {table.name}.{left}/{right}: {exc}")
    return ValidatorResult(issues, checks, errors)
