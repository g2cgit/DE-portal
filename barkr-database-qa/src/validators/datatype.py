from psycopg2 import sql

from ..sot_validator import schema_mappings_for_table, validate_db_schema_type, validate_db_value
from .common import ValidatorResult, make_issue, record_id_expression, table_subset


def validate(conn, schema, rules, qa_run_id, table_filter=None) -> ValidatorResult:
    issues = []
    checks = 0
    for table in table_subset(schema, table_filter).values():
        table_mappings = schema_mappings_for_table(rules, table.name)
        if not table_mappings:
            checks += table.row_count * len(table.columns)
            continue
        for mapping in table_mappings:
            column = table.columns.get(mapping.db_column)
            if column is None:
                continue
            checks += 1
            schema_outcome = validate_db_schema_type(column.data_type, column.max_length, mapping)
            if not schema_outcome.ok:
                issue = make_issue(
                    qa_run_id,
                    rules,
                    table.name,
                    mapping.db_column,
                    None,
                    "TYPE-SCHEMA-001",
                    "PostgreSQL column type must match Barkr SOT",
                    "DATATYPE",
                    "datatype",
                    column.data_type,
                    schema_outcome.expected_value,
                    schema_outcome.message,
                )
                issue.actual_db_type = column.data_type
                issue.expected_db_datatype = mapping.db_datatype
                issue.expected_json_datatype = mapping.json_datatype
                issue.source_json_key = mapping.json_key
                issue.normalization_rule = mapping.process_parsing_rule
                issues.append(issue)
                continue

            checks += table.row_count
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        sql.SQL("SELECT {}, {} FROM {}").format(
                            record_id_expression(table),
                            sql.Identifier(mapping.db_column),
                            sql.Identifier(table.name),
                        )
                    )
                    for record_id, raw_value in cur.fetchall():
                        value_outcome = validate_db_value(raw_value, mapping)
                        if value_outcome.ok:
                            continue
                        issue = make_issue(
                            qa_run_id,
                            rules,
                            table.name,
                            mapping.db_column,
                            record_id,
                            "TYPE-001",
                            "DB value must match Barkr SOT datatype",
                            value_outcome.category,
                            "datatype",
                            raw_value,
                            value_outcome.expected_value,
                            value_outcome.message,
                        )
                        issue.actual_runtime_type = type(raw_value).__name__
                        issue.actual_db_type = column.data_type
                        issue.expected_db_datatype = mapping.db_datatype
                        issue.expected_json_datatype = mapping.json_datatype
                        issue.source_json_key = mapping.json_key
                        issue.normalization_rule = mapping.process_parsing_rule
                        issue.normalized_database_value = value_outcome.normalized_value
                        issues.append(issue)
            except Exception as exc:
                return ValidatorResult(issues, checks, [f"datatype {table.name}.{mapping.db_column}: {exc}"])
    return ValidatorResult(issues, checks, [])
