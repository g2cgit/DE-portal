from psycopg2 import sql

from .common import ValidatorResult, make_issue, table_subset


def validate(conn, schema, rules, qa_run_id, table_filter=None) -> ValidatorResult:
    issues = []
    checks = 0
    errors = []
    for table in table_subset(schema, table_filter).values():
        if not table.primary_keys:
            issues.append(
                make_issue(
                    qa_run_id, rules, table.name, None, None, "UNIQUE-001", "Table must have a primary key",
                    "UNIQUENESS", "primary_key", None, "PRIMARY KEY",
                    f"{table.name} has no primary key constraint.",
                )
            )
            continue
        checks += table.row_count
        try:
            cols = [sql.Identifier(col) for col in table.primary_keys]
            with conn.cursor() as cur:
                cur.execute(
                    sql.SQL("SELECT {}, COUNT(*) FROM {} GROUP BY {} HAVING COUNT(*) > 1 LIMIT 500").format(
                        sql.SQL(", ").join(cols),
                        sql.Identifier(table.name),
                        sql.SQL(", ").join(cols),
                    )
                )
                for row in cur.fetchall():
                    key_values = row[:-1]
                    count = row[-1]
                    issues.append(
                        make_issue(
                            qa_run_id, rules, table.name, ",".join(table.primary_keys), "|".join(map(str, key_values)),
                            "UNIQUE-002", "Primary key must be unique", "UNIQUENESS", "primary_key",
                            f"{key_values} appears {count} times", "one row per primary key",
                            f"{table.name} has duplicate primary-key values.",
                        )
                    )
        except Exception as exc:
            errors.append(f"uniqueness {table.name}: {exc}")
    return ValidatorResult(issues, checks, errors)
