from psycopg2 import sql

from .common import ValidatorResult, make_issue, record_id_expression, table_subset


DEFAULT_PAIRS = [
    ("ah_low_estimate", "ah_low_estimate_usd", "USD-PAIR-001", "Low estimate USD value is required when low estimate is present"),
    ("ah_high_estimate", "ah_high_estimate_usd", "USD-PAIR-002", "High estimate USD value is required when high estimate is present"),
    ("ah_bp_price", "ah_bp_price_usd", "USD-PAIR-003", "Buyer premium USD value is required when buyer premium price is present"),
    ("ah_price", "ah_price_usd", "USD-PAIR-004", "Hammer price USD value is required when hammer price is present"),
]


def validate(conn, schema, rules, qa_run_id, table_filter=None) -> ValidatorResult:
    issues = []
    checks = 0
    errors = []
    for table in table_subset(schema, table_filter).values():
        for source_column, usd_column, rule_id, rule_name in _configured_pairs(rules):
            if source_column not in table.columns or usd_column not in table.columns:
                continue
            checks += table.row_count
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        sql.SQL(
                            "SELECT {}, {}::text, {}::text FROM {} "
                            "WHERE {} IS NOT NULL AND {} IS NULL LIMIT 500"
                        ).format(
                            record_id_expression(table),
                            sql.Identifier(source_column),
                            sql.Identifier(usd_column),
                            sql.Identifier(table.name),
                            sql.Identifier(source_column),
                            sql.Identifier(usd_column),
                        )
                    )
                    for record_id, source_value, usd_value in cur.fetchall():
                        issues.append(
                            make_issue(
                                qa_run_id,
                                rules,
                                table.name,
                                usd_column,
                                record_id,
                                rule_id,
                                rule_name,
                                "USD_PAIR",
                                "usd_pair",
                                usd_value,
                                f"non-null when {source_column} is {source_value}",
                                f"{table.name}.{usd_column} is missing while {source_column} has a value.",
                            )
                        )
            except Exception as exc:
                errors.append(f"usd_pair {table.name}.{source_column}/{usd_column}: {exc}")
    return ValidatorResult(issues, checks, errors)


def _configured_pairs(rules) -> list[tuple[str, str, str, str]]:
    configured = rules.get("usd_pair_rules")
    if not configured:
        return DEFAULT_PAIRS
    return [
        (
            rule["source_column"],
            rule["usd_column"],
            rule.get("rule_id", "USD-PAIR-001"),
            rule.get("rule_name", "USD value is required when source value is present"),
        )
        for rule in configured
    ]
