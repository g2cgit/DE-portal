from urllib.parse import urlparse

from psycopg2 import sql

from .common import ValidatorResult, column_rule_config, make_issue, record_id_expression, table_subset


def validate(conn, schema, rules, qa_run_id, table_filter=None) -> ValidatorResult:
    issues = []
    checks = 0
    errors = []
    for table in table_subset(schema, table_filter).values():
        url_columns = [
            name for name, col in table.columns.items()
            if col.data_type in {"character varying", "text"} and ("url" in name.lower() or _configured_url(rules, table.name, name))
        ]
        for column in url_columns:
            checks += table.row_count
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        sql.SQL("SELECT {}, {}::text FROM {} WHERE {} IS NOT NULL AND BTRIM({}::text) <> ''").format(
                            record_id_expression(table),
                            sql.Identifier(column),
                            sql.Identifier(table.name),
                            sql.Identifier(column),
                            sql.Identifier(column),
                        )
                    )
                    for record_id, actual in cur.fetchall():
                        parsed = urlparse(actual)
                        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                            issues.append(
                                make_issue(
                                    qa_run_id, rules, table.name, column, record_id, "URL-001", "URL must be valid HTTP or HTTPS",
                                    "URL", "url", actual, "http(s)://host/path",
                                    f"{table.name}.{column} is not a valid HTTP/HTTPS URL.",
                                )
                            )
            except Exception as exc:
                errors.append(f"url {table.name}.{column}: {exc}")
    return ValidatorResult(issues, checks, errors)


def _configured_url(rules, table_name, column_name) -> bool:
    return "url" in column_rule_config(rules, table_name, column_name).get("rules", [])
