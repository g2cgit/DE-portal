"""Binary report verdicts; detailed verifier findings remain internal evidence."""
from __future__ import annotations

from collections import Counter


def normalize_report_statuses(value):
    """Normalize report structure without altering source/expected/actual data."""
    if isinstance(value, list):
        return [normalize_report_statuses(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = dict(value)
    for key in ("status", "overall_status"):
        if key in result:
            original = str(result[key] or "UNKNOWN")
            result[key] = "PASS" if original == "PASS" else "FAIL"
            if original not in {"PASS", "FAIL"}:
                explanation_key = "reason" if key == "status" else "overall_reason"
                explanation = result.get(explanation_key)
                result[explanation_key] = f"{original}: {explanation}" if explanation else original
    for key in ("mapping_status", "value_status"):
        if key in result and result[key] not in {"PASS", "FAIL"}:
            result[key.replace("_status", "_assessment")] = result.pop(key)
    for key in ("status_counts", "mapping_status_counts", "value_status_counts"):
        if key not in result:
            continue
        counts = result[key]
        if not isinstance(counts, dict):
            continue
        if key == "status_counts":
            normalized = Counter()
            for status, count in counts.items():
                normalized["PASS" if status == "PASS" else "FAIL"] += count
            if any(status not in {"PASS", "FAIL"} for status in counts):
                result.setdefault("finding_counts", dict(counts))
            result[key] = dict(normalized)
            if "total_checks" in result:
                result["passed_checks"] = normalized.get("PASS", 0)
                result["failed_checks"] = normalized.get("FAIL", 0)
        else:
            result[key] = {status: count for status, count in counts.items() if status in {"PASS", "FAIL"}}
            other = {status: count for status, count in counts.items() if status not in {"PASS", "FAIL"}}
            if other:
                result[key.replace("_status_counts", "_assessment_counts")] = other
    # Traverse known report containers only. Never rewrite a user's data value
    # named "status" inside expected_value, database_value, query parameters, etc.
    for key in ("summary", "comparison", "checks", "rows", "records", "tables", "fields",
                "record_checks", "executions", "verification_queries", "files", "price_row_results"):
        if key in result:
            result[key] = normalize_report_statuses(result[key])
    return result
