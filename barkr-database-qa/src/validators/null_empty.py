from psycopg2 import sql

from .common import ValidatorResult, column_rule_config, make_issue, record_id_expression, table_subset


def validate(conn, schema, rules, qa_run_id, table_filter=None) -> ValidatorResult:
    issues = []
    checks = 0
    errors = []
    for table in table_subset(schema, table_filter).values():
        for column, info in table.columns.items():
            if info.data_type not in {"character varying", "text"}:
                continue
            column_rules = column_rule_config(rules, table.name, column)
            configured_rules = column_rules.get("rules", [])
            checks += table.row_count
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        sql.SQL("SELECT {}, {}::text FROM {} WHERE {} IS NOT NULL AND BTRIM({}::text) = '' LIMIT 500").format(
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
                                qa_run_id, rules, table.name, column, record_id, "NULL-001", "Empty string check",
                                "NULL_EMPTY", "null_empty", actual, "meaningful value or NULL",
                                f"{table.name}.{column} contains an empty or whitespace-only string.",
                            )
                        )
                    if "trimmed" in configured_rules:
                        cur.execute(
                            sql.SQL("SELECT {}, {}::text FROM {} WHERE {} IS NOT NULL AND {}::text <> BTRIM({}::text) LIMIT 500").format(
                                record_id_expression(table),
                                sql.Identifier(column),
                                sql.Identifier(table.name),
                                sql.Identifier(column),
                                sql.Identifier(column),
                                sql.Identifier(column),
                            )
                        )
                        for record_id, actual in cur.fetchall():
                            issues.append(
                                make_issue(
                                    qa_run_id, rules, table.name, column, record_id, "NULL-002", "Text value must be trimmed",
                                    "NULL_EMPTY", "null_empty", actual, "no leading or trailing whitespace",
                                    f"{table.name}.{column} contains leading or trailing whitespace.",
                                )
                            )
            except Exception as exc:
                errors.append(f"null_empty {table.name}.{column}: {exc}")
    return ValidatorResult(issues, checks, errors)
