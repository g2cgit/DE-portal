"""Validate JSON against the engine-owned SOT files without connecting to a DB."""
from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlparse

WORKSPACE = Path(__file__).resolve().parents[1]
DEFAULT_PROJECT = WORKSPACE / "barkr-database-qa"
MISSING = object()
KNOWN_RULES = {"required", "required_key", "required_value", "uuid", "unique", "string", "integer", "float",
               "numeric", "boolean", "binary_integer", "string_or_string_list", "trimmed", "no_placeholder",
               "allowed_values", "asset_type_match", "currency_code", "no_currency_symbol", "url", "non_negative",
               "positive", "realistic_year", "date_yyyy_mm_dd", "source_fidelity", "default_when_missing_source"}


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _records(payload, table):
    if isinstance(payload, list):
        groups = [(table, payload)]
    elif isinstance(payload, dict):
        groups = next(([(table, payload[key])] for key in ("records", "data", "items", "rows")
                       if isinstance(payload.get(key), list)), None)
        if groups is None:
            groups = [(table, [payload])] if any(_key(k) == "asset_type" for k in payload) else [
                (key, value) for key, value in payload.items() if isinstance(value, list)]
            if not groups:
                groups = [(table, [payload])] if payload else []
    else:
        raise ValueError("Input must contain a JSON object or an array of objects.")
    for name, values in groups:
        for index, record in enumerate(values, 1):
            if not isinstance(record, dict):
                raise ValueError(f"{name} record {index} must be an object.")
            yield name, index, record


def _key(value):
    value = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(value))
    return re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")


def _normalized(value):
    if isinstance(value, dict):
        result = {}
        for key, child in value.items():
            name = _key(key)
            if name in result:
                raise ValueError(f"Ambiguous normalized JSON key: {key}")
            result[name] = _normalized(child)
        return result
    if isinstance(value, list):
        return [_normalized(child) for child in value]
    return value


def _values(record, path):
    """Resolve flat fields and nested paths such as asset_price[].amount."""
    head, _, tail = path.partition(".")
    array = head.endswith("[]")
    name = head[:-2] if array else head
    value = record.get(_key(name), MISSING) if isinstance(record, dict) else MISSING
    if array:
        if value is MISSING:
            return
        elif not isinstance(value, list):
            raise ValueError(f"{name} must be an array of objects.")
        else:
            for index, item in enumerate(value):
                if not isinstance(item, dict):
                    raise ValueError(f"{name}[{index}] must be an object.")
                if tail:
                    for field, child in _values(item, tail):
                        yield f"{name}[{index}].{field}", child
                else:
                    yield f"{name}[{index}]", item
    elif tail:
        if value is MISSING:
            yield path, MISSING
        elif not isinstance(value, dict):
            raise ValueError(f"{name} must be an object.")
        else:
            for field, child in _values(value, tail):
                yield f"{name}.{field}", child
    else:
        yield name, value


def _schema(path):
    """Read column metadata from the supplied pg_dump CREATE TABLE statements.

    SQL is metadata only and is never executed. This is not a general SQL parser.
    """
    sql = re.sub(r"--[^\n]*", "", path.read_text(encoding="utf-8-sig"))
    tables = {}
    for table, body in re.findall(r'CREATE TABLE\s+public\."([^"]+)"\s*\((.*?)\n\);', sql, re.S | re.I):
        columns = {}
        for line in body.splitlines():
            match = re.match(r'\s*"?(\w+)"?\s+(.+?)(?:,\s*)?$', line)
            if match:
                column, spec = match.groups()
                if column.upper() in {"CONSTRAINT", "PRIMARY", "FOREIGN", "UNIQUE", "CHECK"}:
                    continue
                datatype = re.split(r"\s+(?:DEFAULT|NOT NULL|NULL|CONSTRAINT|CHECK|REFERENCES|GENERATED|PRIMARY KEY|UNIQUE)\b", spec, flags=re.I)[0].rstrip(",")
                columns[column] = {"type": datatype.lower(), "nullable": "NOT NULL" not in spec.upper()}
        tables[table] = columns
    if not tables:
        raise ValueError("No supported public CREATE TABLE definitions found in the schema SQL.")
    return tables


def _number(value):
    if isinstance(value, bool):
        raise ValueError("Boolean is not a numeric value.")
    number = Decimal(str(value).strip())
    if not number.is_finite():
        raise ValueError("Numeric values must be finite.")
    return number


def _validate(value, config):
    tags = set(config.get("rules") or [])
    datatype = str(config.get("json_data_type") or config.get("data_type") or "").lower()
    datatype = datatype.replace("optional[", "").rstrip("]").replace("srting", "string")
    datatype = {"str": "string", "int": "integer", "bool": "boolean"}.get(datatype, datatype)
    unknown = tags - KNOWN_RULES
    if unknown:
        raise ValueError(f"Unsupported SOT rule tags: {sorted(unknown)}")
    if datatype and not any(name in datatype for name in ("string", "integer", "float", "numeric", "decimal", "double", "boolean", "uuid")):
        raise ValueError(f"Unsupported SOT datatype: {datatype}")
    nullable = config.get("nullable", config.get("db_nullable", True))
    if value is MISSING:
        if "required_key" in tags or (nullable is False and tags & {"required", "required_value"}):
            raise ValueError("Required JSON field is missing.")
        return
    if value is None or value == "":
        if nullable is False:
            raise ValueError("A non-null, non-empty value is required.")
        return
    if "string_or_string_list" in tags or "list of strings" in datatype:
        if not isinstance(value, str) and not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
            raise ValueError("Expected a string or list of strings.")
    elif "string" in datatype or "string" in tags:
        if not isinstance(value, str):
            raise ValueError("Expected a JSON string.")
    if ("integer" in datatype and "float" not in datatype) or "integer" in tags or "binary_integer" in tags:
        number = _number(value)
        if number != number.to_integral_value():
            raise ValueError("Expected a whole integer value.")
    elif any(t in datatype for t in ("float", "numeric", "decimal", "double")) or tags & {"float", "numeric"}:
        _number(value)
    if ("binary_integer" in tags or "1 or 0" in datatype) and (isinstance(value, bool) or value not in (0, 1)):
        raise ValueError("Expected integer 0 or 1.")
    if "boolean" in datatype or "boolean" in tags:
        if not isinstance(value, bool):
            raise ValueError("Expected a JSON boolean.")
    if "uuid" in tags or "uuid" in datatype:
        uuid.UUID(str(value))
    if "date_yyyy_mm_dd" in tags:
        if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError("Expected a date in YYYY-MM-DD format.")
        date.fromisoformat(value)
    if "trimmed" in tags and isinstance(value, str) and value != value.strip():
        raise ValueError("Leading or trailing whitespace is not allowed.")
    if "no_placeholder" in tags and isinstance(value, str) and value.strip().lower() in {"n/a", "na", "none", "null", "unknown", "-"}:
        raise ValueError("Placeholder text is not allowed; use the configured null policy.")
    if config.get("allowed_values") is not None and value not in config["allowed_values"]:
        raise ValueError(f"Expected one of {config['allowed_values']}.")
    if "currency_code" in tags and not re.fullmatch(r"[A-Z]{3}", str(value)):
        raise ValueError("Expected a three-letter uppercase currency code.")
    if "no_currency_symbol" in tags and isinstance(value, str) and re.search(r"[$€£¥]", value):
        raise ValueError("Currency symbols are not allowed in this field.")
    if "url" in tags:
        parsed = urlparse(str(value))
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("Expected an HTTP or HTTPS URL.")
    if "non_negative" in tags and _number(value) < 0:
        raise ValueError("Expected a non-negative number.")
    if "positive" in tags and _number(value) <= 0:
        raise ValueError("Expected a positive number.")
    if "realistic_year" in tags and not 1000 <= _number(value) <= datetime.now(timezone.utc).year:
        raise ValueError("Year is outside the configured realistic range.")


def _db_value(value, spec):
    if value is MISSING:
        return
    if value is None or value == "":
        if not spec["nullable"]:
            raise ValueError("Database column does not allow NULL.")
        return
    datatype = spec["type"]
    if datatype.startswith(("character varying", "varchar", "text")):
        if not isinstance(value, str):
            raise ValueError("Database column requires text.")
        length = re.search(r"\((\d+)\)", datatype)
        if length and len(value) > int(length[1]):
            raise ValueError(f"Value exceeds database maximum length {length[1]}.")
    elif datatype in {"smallint", "integer", "bigint"}:
        number = _number(value)
        bits = {"smallint": 16, "integer": 32, "bigint": 64}[datatype]
        if number != number.to_integral_value() or not -(2 ** (bits - 1)) <= number < 2 ** (bits - 1):
            raise ValueError(f"Value is outside the PostgreSQL {datatype} range.")
    elif datatype.startswith(("numeric", "decimal", "double precision", "real")):
        number = _number(value)
        if datatype in {"real", "double precision"} and (not math.isfinite(float(number)) or (datatype == "real" and abs(number) > Decimal('3.4028235e38'))):
            raise ValueError("Value exceeds the database floating-point range.")
        precision = re.search(r"\((\d+),\s*(\d+)\)", datatype)
        if precision and abs(number) >= Decimal(10) ** (int(precision[1]) - int(precision[2])):
            raise ValueError("Value exceeds the database numeric precision.")
    elif datatype == "uuid":
        uuid.UUID(str(value))
    elif datatype.startswith(("timestamp", "date")):
        datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    elif datatype == "boolean" and not (isinstance(value, bool) or str(value).lower() in {"yes", "no", "true", "false", "0", "1"}):
        raise ValueError("Value cannot be converted to a database boolean.")
    elif not (datatype == "boolean" or datatype.startswith(("character varying", "varchar", "text", "numeric", "decimal", "double precision", "real", "timestamp", "date")) or datatype in {"uuid", "integer", "bigint", "smallint"}):
        raise ValueError(f"Unsupported database datatype: {datatype}")


def check_sot_json(input_path, output_path, *, project=DEFAULT_PROJECT, database_schema=None):
    """Always write a PASS/FAIL report; invalid input/configuration fails closed."""
    source, output, project = Path(input_path).resolve(), Path(output_path).resolve(), Path(project).resolve()
    schema_path = Path(database_schema).resolve() if database_schema else project / "verified-barkr-database.sql"
    if output in {source, schema_path} or output.is_relative_to(project / "config"):
        raise ValueError("Report path must not overwrite input, schema, or SOT configuration.")
    report = {"status": "FAIL", "input_file": str(source), "input_sha256": None,
              "database_schema": str(schema_path), "rules_sha256": {},
              "checked_at": datetime.now(timezone.utc).isoformat(), "records": 0, "checks": 0, "issues": [], "review_records": []}
    def issue(table, index, record, field, category, actual, expected, message):
        report["issues"].append({"table_name": table, "record_index": index,
            "record_id": str(next((v for k, v in record.items() if _key(k) == "id"), index)),
            "column_name": field, "rule_id": "SOT-" + category, "rule_name": "SOT " + category.lower(),
            "category": category, "severity": "ERROR", "status": "FAIL", "actual_value": None if actual is MISSING else actual,
            "expected_value": expected, "message": message})
    try:
        raw = source.read_bytes()
        report["input_sha256"] = hashlib.sha256(raw).hexdigest()
        payload = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_object,
                             parse_constant=lambda v: (_ for _ in ()).throw(ValueError(f"Invalid JSON number {v}")))
        del raw
        schema = _schema(schema_path)
        report["schema_sha256"] = hashlib.sha256(schema_path.read_bytes()).hexdigest()
        rules_cache, seen = {}, {}
        for table, index, record in _records(payload, source.stem):
            report["records"] += 1
            normalized = _normalized(record)
            asset = str(normalized.get("asset_type", "")).lower()
            fingerprint = hashlib.sha256(json.dumps({_key(k): v for k, v in record.items()}, sort_keys=True,
                                                   ensure_ascii=True, default=str).encode()).hexdigest()
            trace = {"table": table, "recordId": str(normalized.get("id", index)),
                     "fingerprint": fingerprint, "checkedFields": ["asset_type"]}
            report["review_records"].append(trace)
            if asset not in {"artwork", "watch", "jewelry", "card", "car", "jet", "memorabilia", "gpu"}:
                issue(table, index, record, "asset_type", "ASSET", asset, "Supported asset_type", "Missing or unsupported asset_type; no SOT rules can be selected.")
                continue
            if asset not in rules_cache:
                path = project / "config" / "sot_feature_rules" / f"{asset}.json"
                content = path.read_bytes()
                rules_cache[asset] = json.loads(content)
                report["rules_sha256"][asset] = hashlib.sha256(content).hexdigest()
            rules = rules_cache[asset]
            if not rules.get("features"):
                raise ValueError(f"No SOT feature definitions configured for {asset}.")
            configs = [(config.get("json_key") or name, config, False) for name, config in rules["features"].items()
                       if not config.get("qa_excluded")]
            # Only direct columns are compared with DDL; lookup/derived FK values are resolved later by DB QA.
            for mapping in rules.get("mappings", []):
                key, column = mapping.get("json_key"), mapping.get("db_column", "")
                if key and not mapping.get("qa_excluded") and not column.endswith("_id"):
                    configs.append((key, mapping, True))
            for key, config, db_only in configs:
                try:
                    values = list(_values(normalized, key))
                except ValueError as exc:
                    issue(table, index, record, key, "STRUCTURE", None, "SOT field structure", str(exc))
                    continue
                for field, value in values:
                    report["checks"] += 1
                    checked_field = _key(field.split(".")[0].split("[")[0])
                    if value is not MISSING and checked_field not in trace["checkedFields"]:
                        trace["checkedFields"].append(checked_field)
                    try:
                        if not db_only:
                            _validate(value, config)
                            if _key(key) == "asset_type" and value != rules.get("asset_type"):
                                raise ValueError(f"Expected asset_type {rules.get('asset_type')}.")
                            if "unique" in config.get("rules", []) and value is not MISSING and value is not None:
                                token = (asset, key, json.dumps(value, sort_keys=True))
                                if token in seen:
                                    raise ValueError("Duplicate value for a SOT unique field.")
                                seen[token] = True
                        if value is not MISSING or (db_only and "[" in field):
                            spec = schema.get(config.get("db_table"), {}).get(config.get("db_column"))
                            if spec is None and config.get("db_table") and config.get("db_column"):
                                raise ValueError(f"Mapped database column {config['db_table']}.{config['db_column']} is absent from schema SQL.")
                            if spec and (db_only or not config.get("db_column", "").endswith("_id")):
                                if value is MISSING and not spec["nullable"]:
                                    raise ValueError("Required nested database value is missing.")
                                db_value = value
                                if isinstance(value, list) and (config.get("db_table"), config.get("db_column")) in {("CardPlayer", "player"), ("LeagueTeam", "team")}:
                                    if len(value) != 1:
                                        raise ValueError("The mapped database foreign key supports exactly one player/team value.")
                                    db_value = value[0]
                                _db_value(db_value, spec)
                    except (ValueError, TypeError, InvalidOperation, OverflowError) as exc:
                        issue(table, index, record, field, "VALUE", value,
                              {k: config[k] for k in ("json_data_type", "rules", "allowed_values", "db_table", "db_column") if k in config}, str(exc))
        if report["records"] == 0 or report["checks"] == 0:
            issue(source.stem, 0, {}, "", "EMPTY", None, "At least one record with SOT checks", "No records or SOT checks were available.")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        issue(source.stem, 0, {}, "", "INPUT", None, "Valid input, SOT configuration and schema SQL", f"{type(exc).__name__}: {exc}")
    report["status"] = "FAIL" if report["issues"] else "PASS"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=True, default=str) + "\n", encoding="utf-8")
    return report


def verify_sot_json(input_json_path, output_json_path, *, database_schema=None, project=DEFAULT_PROJECT):
    """Compatibility API used by the supplied confirm_sot_json.py script."""
    return check_sot_json(input_json_path, output_json_path, database_schema=database_schema, project=project)["issues"]
