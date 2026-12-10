from psycopg2 import sql

from .common import ValidatorResult, make_issue, record_id_expression, table_subset


def validate(conn, schema, rules, qa_run_id, table_filter=None) -> ValidatorResult:
    issues = []
    checks = 0
    errors = []
    for table in table_subset(schema, table_filter).values():
        for fk in table.foreign_keys:
            checks += table.row_count
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        sql.SQL(
                            """
                            SELECT {record_id}, child.{child_column}::text
                            FROM {child_table} child
                            LEFT JOIN {parent_table} parent
                              ON child.{child_column} = parent.{parent_column}
                            WHERE child.{child_column} IS NOT NULL
                              AND parent.{parent_column} IS NULL
                            LIMIT 500
                            """
                        ).format(
                            record_id=record_id_expression(table),
                            child_table=sql.Identifier(table.name),
                            child_column=sql.Identifier(fk.column),
                            parent_table=sql.Identifier(fk.references_table),
                            parent_column=sql.Identifier(fk.references_column),
                        )
                    )
                    for record_id, actual in cur.fetchall():
                        issues.append(
                            make_issue(
                                qa_run_id, rules, table.name, fk.column, record_id, "FK-001", "Foreign key reference must exist",
                                "FOREIGN_KEY", "foreign_key", actual, f"{fk.references_table}.{fk.references_column}",
                                f"{table.name}.{fk.column} references missing {fk.references_table}.{fk.references_column}.",
                            )
                        )
            except Exception as exc:
                errors.append(f"foreign_key {table.name}.{fk.column}: {exc}")
    return ValidatorResult(issues, checks, errors)
