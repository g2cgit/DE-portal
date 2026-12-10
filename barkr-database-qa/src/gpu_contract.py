"""GPUV2 workbook checks. These validate values and never repair source data."""
from decimal import Decimal, InvalidOperation
import re


COUNT_ROWS = {"rack_count": 57, "server_per_rack": 58, "server_count": 59,
              "gpu_per_rack": 60, "gpu_per_server": 61, "gpu_count": 62}

# Explicit user-approved exclusions, independent of whether a column exists.
QA_EXCLUDED_COLUMNS = frozenset({
    ("AssetListing", "asset_price_id"),
    ("GPUFeatures", "rack_price"), ("GPUFeatures", "server_price"),
    ("GPUFeatures", "gpu_price"), ("GPUFeatures", "total_price"),
})


def classify_schema_rows(workbook_rows, live_schema):
    columns = {(row["table_name"], row["column_name"]) for row in live_schema}
    ignored = [row for row in workbook_rows if (row["table"], row["column"]) in QA_EXCLUDED_COLUMNS]
    missing = [row for row in workbook_rows if (row["table"], row["column"]) not in columns
               and (row["table"], row["column"]) not in QA_EXCLUDED_COLUMNS]
    return {"ignored_workbook_columns": ignored, "blocking_missing_workbook_columns": missing,
            "schema_status": "FAIL" if missing else "PASS"}


def parse_count(value):
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("A boolean is not a GPU count.")
    if isinstance(value, str) and not re.fullmatch(r"[+-]?\d+", value.strip()):
        raise ValueError("Count text must contain a whole base-10 integer.")
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("Count must be an integer or NULL.") from None
    if not number.is_finite() or number != number.to_integral_value():
        raise ValueError("Count must be finite and mathematically whole.")
    return int(number)


def evaluate_gpu_contract(values, *, system_type_available=True):
    """Return supported workbook checks; omit formulas with unavailable inputs."""
    checks, counts = [], {}
    system_type = values.get("system_type")
    if "asset_type" in values:
        checks.append({"check_id": "GPU-WORKBOOK-ASSET-TYPE", "field": "asset_type", "table": "AssetType",
                       "expected": "GPU", "actual": values["asset_type"], "status": "PASS" if values["asset_type"] == "GPU" else "FAIL",
                       "message": "GPUV2 requires asset_type = 'GPU'.", "workbook_row": 5})
    if str(values.get("data_source") or "").strip().casefold() == "marketplace":
        checks.append({"check_id": "GPU-WORKBOOK-DATA-SOURCE-CASE", "field": "data_source", "table": "DataSource",
                       "expected": "Marketplace", "actual": values["data_source"], "status": "PASS" if values["data_source"] == "Marketplace" else "FAIL",
                       "message": "GPUV2 normalizes this data source to 'Marketplace'.", "workbook_row": 35})
    if system_type_available:
        if system_type is None:
            status, message = "NOT_VERIFIABLE", "NULL system_type requires the unresolved GPUSystem lookup policy described in GPUV2 rows 50 and 56."
        elif system_type not in {"rack", "server"}:
            status, message = "FAIL", f"GPUV2 allows system_type 'rack', 'server', or policy-reviewed NULL; stored value is {system_type!r}."
        else:
            status, message = "PASS", "System type matches the GPUV2 allowed values."
        checks.append({"check_id": "GPU-WORKBOOK-SYSTEM-TYPE", "field": "system_type", "table": "GPUSystem",
                       "expected": ["rack", "server", None], "actual": system_type, "status": status, "message": message, "workbook_row": 50})
    for field, workbook_row in COUNT_ROWS.items():
        value = values.get(field)
        try:
            counts[field] = parse_count(value)
            status, message = "PASS", "NULL is allowed for this count." if value is None else "Count is finite and mathematically whole."
        except ValueError as exc:
            status, message = "TYPE_ERROR", str(exc)
        checks.append({"check_id": "GPU-WORKBOOK-INTEGER-" + field.upper().replace("_", "-"), "field": field,
                       "table": "GPUFeatures", "expected": "integer or NULL", "actual": value,
                       "status": status, "message": message, "workbook_row": workbook_row})
    if system_type_available and system_type == "rack":
        formulas = (
            ("GPU-WORKBOOK-SERVER-COUNT", "server_count", ("server_per_rack", "rack_count"), 59),
            ("GPU-WORKBOOK-GPU-COUNT-BY-RACK", "gpu_count", ("gpu_per_rack", "rack_count"), 62),
            ("GPU-WORKBOOK-GPU-COUNT-BY-SERVER", "gpu_count", ("gpu_per_server", "server_per_rack", "rack_count"), 62),
        )
        for check_id, field, inputs, workbook_row in formulas:
            if any(counts.get(name) is None for name in (field, *inputs)):
                continue
            expected = 1
            for name in inputs:
                expected *= counts[name]
            actual = counts[field]
            checks.append({"check_id": check_id, "field": field, "table": "GPUFeatures", "expected": expected,
                           "actual": actual, "status": "PASS" if actual == expected else "FAIL",
                           "message": f"GPUV2 requires {field} = {' * '.join(inputs)}. Stored value {actual}; calculated value {expected}. No values were overwritten.",
                           "workbook_row": workbook_row, "formula_inputs": {name: counts[name] for name in inputs}})
    return checks
