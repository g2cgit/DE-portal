import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .schema_inspector import ColumnInfo, TableInfo


@dataclass
class JsonTable:
    name: str
    source_file: Path
    records: list[dict[str, Any]]


@dataclass
class JsonDataSource:
    tables: dict[str, JsonTable]
    schema: dict[str, TableInfo]

    @property
    def is_file_source(self) -> bool:
        return True

    def records_for(self, table_name: str) -> list[dict[str, Any]]:
        table = self.tables.get(table_name)
        return table.records if table else []


def load_json_input(input_dir: Path) -> JsonDataSource:
    input_dir.mkdir(parents=True, exist_ok=True)
    json_paths = sorted(path for path in input_dir.glob("*.json") if path.is_file())
    if not json_paths:
        raise FileNotFoundError(f"No JSON input files found in {input_dir}")
    return load_json_files(json_paths)


def load_json_file(path: Path) -> JsonDataSource:
    if not path.exists() or not path.is_file():
        raise FileNotFoundError(f"JSON input file not found: {path}")
    return load_json_files([path])


def load_json_files(json_paths: list[Path]) -> JsonDataSource:
    tables: dict[str, JsonTable] = {}
    for path in json_paths:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
        for table_name, records in _tables_from_payload(path, payload).items():
            normalized_records = [_normalize_record(record) for record in records]
            if table_name in tables:
                tables[table_name].records.extend(normalized_records)
            else:
                tables[table_name] = JsonTable(table_name, path, normalized_records)

    schema = {name: _table_info(table) for name, table in tables.items()}
    return JsonDataSource(tables=tables, schema=schema)


def _tables_from_payload(path: Path, payload) -> dict[str, list[dict[str, Any]]]:
    if isinstance(payload, list):
        return {path.stem: _coerce_records(payload)}
    if not isinstance(payload, dict):
        raise ValueError(f"{path.name} must contain a JSON array or object")

    for key in ("records", "data", "items", "rows"):
        if isinstance(payload.get(key), list):
            return {path.stem: _coerce_records(payload[key])}

    table_payloads = {
        _normalize_column_name(key): _coerce_records(value)
        for key, value in payload.items()
        if isinstance(value, list) and all(isinstance(item, dict) for item in value)
    }
    if table_payloads:
        return table_payloads

    if all(not isinstance(value, (list, dict)) for value in payload.values()):
        return {path.stem: [_normalize_record(payload)]}

    raise ValueError(f"{path.name} does not contain a recognizable record list")


def _coerce_records(records: list) -> list[dict[str, Any]]:
    if not all(isinstance(record, dict) for record in records):
        raise ValueError("JSON record arrays must contain objects")
    return records


def _normalize_record(record: dict[str, Any]) -> dict[str, Any]:
    normalized = {}
    for key, value in record.items():
        normalized[_normalize_column_name(str(key))] = value
    return normalized


def _normalize_column_name(name: str) -> str:
    normalized = []
    previous_was_lower = False
    for char in name.strip():
        if char.isupper() and previous_was_lower:
            normalized.append("_")
        if char.isalnum():
            normalized.append(char.lower())
            previous_was_lower = char.islower() or char.isdigit()
        else:
            if normalized and normalized[-1] != "_":
                normalized.append("_")
            previous_was_lower = False
    return "".join(normalized).strip("_")


def _table_info(table: JsonTable) -> TableInfo:
    column_names = []
    seen = set()
    for record in table.records:
        for column in record:
            if column not in seen:
                seen.add(column)
                column_names.append(column)

    columns = {
        column: ColumnInfo(
            name=column,
            data_type=_infer_data_type([record.get(column) for record in table.records]),
            nullable=any(_is_empty(record.get(column)) for record in table.records),
        )
        for column in column_names
    }
    primary_keys = [column for column in ("id", "uuid", "record_id") if column in columns][:1]
    return TableInfo(
        name=table.name,
        columns=columns,
        primary_keys=primary_keys,
        row_count=len(table.records),
    )


def _infer_data_type(values: list[Any]) -> str:
    present = [value for value in values if not _is_empty(value)]
    if not present:
        return "text"
    if all(isinstance(value, bool) for value in present):
        return "boolean"
    if all(isinstance(value, int) and not isinstance(value, bool) for value in present):
        return "integer"
    if all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in present):
        return "numeric"
    return "text"


def _is_empty(value) -> bool:
    return value is None or str(value).strip() == ""
