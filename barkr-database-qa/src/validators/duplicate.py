from psycopg2 import sql

from .common import ValidatorResult, make_issue, table_subset


def validate(conn, schema, rules, qa_run_id, table_filter=None) -> ValidatorResult:
    issues = []
    checks = 0
    errors = []
    for table in table_subset(schema, table_filter).values():
        configured_rules = rules.get("duplicate_rules", {}).get(table.name, [])
        configured_rules.extend(rules.get("table_rules", {}).get(table.name, {}).get("_potential_duplicates", []))
        for rule in _unique_rules(configured_rules):
            fields = [field for field in rule.get("fields", []) if field in table.columns]
            if not fields:
                continue
            checks += table.row_count
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        sql.SQL("SELECT {}, COUNT(*) FROM {} GROUP BY {} HAVING COUNT(*) > 1 LIMIT 500").format(
                            sql.SQL(", ").join(sql.Identifier(field) for field in fields),
                            sql.Identifier(table.name),
                            sql.SQL(", ").join(sql.Identifier(field) for field in fields),
                        )
                    )
                    for row in cur.fetchall():
                        values = row[:-1]
                        count = row[-1]
                        duplicate_type = rule.get("duplicate_type", "POTENTIAL")
                        issues.append(
                            make_issue(
                                qa_run_id, rules, table.name, ",".join(fields), None, rule.get("rule_id", "DUP-001"),
                                rule.get("rule_name", "Configured duplicate detection"), "DUPLICATE",
                                "duplicate_exact" if duplicate_type == "EXACT" else "duplicate_potential",
                                dict(zip(fields, map(str, values))), "unique combination",
                                f"{table.name} has {count} records sharing configured duplicate fields: {', '.join(fields)}.",
                            )
                        )
            except Exception as exc:
                errors.append(f"duplicate {table.name}: {exc}")
    return ValidatorResult(issues, checks, errors)


def _unique_rules(configured_rules: list[dict]) -> list[dict]:
    unique = []
    seen = set()
    for rule in configured_rules:
        key = rule.get("rule_id") or tuple(rule.get("fields", []))
        if key in seen:
            continue
        seen.add(key)
        unique.append(rule)
    return unique
