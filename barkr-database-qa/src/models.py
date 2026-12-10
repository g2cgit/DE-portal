from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4


@dataclass
class QAIssue:
    qa_run_id: str
    timestamp: str
    table_name: str
    column_name: str | None
    record_id: str | None
    lot_url: str | None
    rule_id: str
    rule_name: str
    category: str
    severity: str
    status: str
    actual_value: Any
    expected_value: Any
    message: str
    source_text: Any = None
    raw_source_text: Any = None
    normalized_source_text: Any = None
    source_section: str | None = None
    source_location: str | None = None
    normalized_database_value: Any = None
    normalized_website_value: Any = None
    comparison_method: str | None = None
    confidence: str | None = None
    database_value: Any = None
    source_value: Any = None
    source_evidence: Any = None
    actual_runtime_type: str | None = None
    actual_db_type: str | None = None
    expected_db_datatype: str | None = None
    expected_json_datatype: str | None = None
    source_json_key: str | None = None
    normalization_rule: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def new_issue(
    qa_run_id: str,
    table_name: str,
    column_name: str | None,
    record_id: str | None,
    rule_id: str,
    rule_name: str,
    category: str,
    severity: str,
    actual_value: Any,
    expected_value: Any,
    message: str,
) -> QAIssue:
    return QAIssue(
        qa_run_id=qa_run_id,
        timestamp=datetime.now(timezone.utc).isoformat(),
        table_name=table_name,
        column_name=column_name,
        record_id=record_id,
        lot_url=None,
        rule_id=rule_id,
        rule_name=rule_name,
        category=category,
        severity=severity,
        status="FAIL",
        actual_value=actual_value,
        expected_value=expected_value,
        message=message,
    )


def new_run_id() -> str:
    return str(uuid4())
