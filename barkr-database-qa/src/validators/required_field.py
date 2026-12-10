from psycopg2 import sql

from .common import ValidatorResult, configured_required_fields, make_issue, record_id_expression, table_subset


RULE_ID = "REQ-001"


def validate(conn, schema, rules, qa_run_id, table_filter=None) -> ValidatorResult:
    issues = []
    checks = 0
    errors = []
    for table in table_subset(schema, table_filter).values():
        required_columns = {name for name, col in table.columns.items() if not col.nullable}
        required_columns.update(configured_required_fields(rules, table.name))
        for column in sorted(required_columns):
            if column not in table.columns:
                continue
            checks += table.row_count
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        sql.SQL("SELECT {}, {}::text FROM {} WHERE {} IS NULL OR BTRIM({}::text) = '' LIMIT 500").format(
                            record_id_expression(table),
                            sql.Identifier(column),
                            sql.Identifier(table.name),
                            sql.Identifier(column),
                            sql.Identifier(column),
                        )
                    )
                    for record_id, actual in cur.fetchall():
                        issues.append(
                            make_issue(
                                qa_run_id, rules, table.name, column, record_id, RULE_ID, "Required field must be populated",
                                "REQUIRED_FIELD", "required_field", actual, "non-null and non-empty",
                                f"{table.name}.{column} is required but is null or empty.",
                            )
                        )
            except Exception as exc:
                errors.append(f"required_field {table.name}.{column}: {exc}")
    return ValidatorResult(issues, checks, errors)
