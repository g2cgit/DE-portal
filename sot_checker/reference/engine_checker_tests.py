import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

WORKSPACE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(WORKSPACE))
from sot_checker.checker import check_sot_json, _validate
from sot_checker import confirm_sot_json


@pytest.fixture
def setup(tmp_path):
    project = tmp_path / "engine"
    rules = project / "config/sot_feature_rules"
    rules.mkdir(parents=True)
    features = {
        "id": {"json_key": "ID", "json_data_type": "string", "nullable": False, "rules": ["uuid", "unique", "required"]},
        "asset_type": {"json_data_type": "string", "nullable": False, "rules": ["required"], "allowed_values": ["Watch"]},
        "count": {"json_data_type": "integer", "nullable": False, "rules": ["required", "non_negative"], "db_table": "Sample", "db_column": "count"},
        "title": {"json_data_type": "string", "nullable": True, "db_table": "Sample", "db_column": "title"},
        "sale_date": {"json_data_type": "string", "nullable": True, "rules": ["date_yyyy_mm_dd"]},
    }
    (rules / "watch.json").write_text(json.dumps({"asset_type": "Watch", "features": features, "mappings": [
        {"json_key": "asset_price[].amount", "db_table": "Sample", "db_column": "amount"}]}))
    (project / "verified-barkr-database.sql").write_text('CREATE TABLE public."Sample" (\n count integer NOT NULL,\n title character varying(5),\n amount numeric NOT NULL\n);\n')
    (project / "config/qa_rules.json").write_text('{"global_rules": {"datatype_validation": true}}')
    source = tmp_path / "watch.json"
    row = {"ID": "d2bd3cc0-cdc3-41ea-8263-590d927d2b28", "asset_type": "Watch", "count": 2, "title": "Watch", "sale_date": "2026-11-30", "asset_price": [{"amount": 4.5}]}
    source.write_text(json.dumps([row]))
    return project, source, row, tmp_path / "report.json"


def check(setup, payload=None):
    project, source, row, output = setup
    if payload is not None:
        source.write_text(json.dumps(payload))
    report = check_sot_json(source, output, project=project)
    assert json.loads(output.read_text()) == report
    return report


def test_pass_preserves_original_and_records_rule_fingerprints(setup):
    original = setup[1].read_bytes()
    report = check(setup)
    assert report["status"] == "PASS" and report["checks"] > 0
    assert report["rules_sha256"]["watch"] and report["schema_sha256"]
    assert setup[1].read_bytes() == original


@pytest.mark.parametrize("datatype,value", [("Optional[int]", 2), ("Optional[str]", "text"),
    ("bool", True), ("srting", "text"), ("integer or float or null", 2.5), ("string or list of strings", ["one"])])
def test_existing_sot_type_spellings(datatype, value):
    _validate(value, {"json_data_type": datatype})


@pytest.mark.parametrize("datatype,value", [("Optional[int]", "wrong"), ("Optional[str]", 2),
    ("bool", "true"), ("integer or null (1 or 0)", 5), ("unsupported", "value")])
def test_sot_type_spellings_reject_wrong_values(datatype, value):
    with pytest.raises((ValueError, ArithmeticError)):
        _validate(value, {"json_data_type": datatype})


def test_single_record_with_nested_price_array_is_checked(setup):
    assert check(setup, setup[2])["status"] == "PASS"


def test_duplicate_json_keys_fail_instead_of_silently_discarding_data(setup):
    setup[1].write_text('[{"asset_type":"Watch", "asset_type":"GPU"}]')
    assert "Duplicate JSON key" in check(setup)["issues"][0]["message"]


def test_normalized_key_collisions_fail_instead_of_discarding_data(setup):
    row = {**setup[2], "id": "another-value"}
    assert "Ambiguous normalized JSON key" in check(setup, [row])["issues"][0]["message"]


@pytest.mark.parametrize("field,value", [("count", 1.5), ("count", True), ("count", -1), ("count", 2**31),
    ("title", "Too long"), ("ID", "wrong"), ("sale_date", "2026-02-30"), ("asset_type", "Unknown"),
    ("asset_price", [{"amount": "not numeric"}]), ("asset_price", [{"amount": None}]),
    ("asset_price", [{}]), ("asset_price", "bad"), ("asset_price", [5])])
def test_invalid_values_fail_with_field_evidence(setup, field, value):
    row = {**setup[2], field: value}
    report = check(setup, [row])
    assert report["status"] == "FAIL" and report["issues"]
    assert any(issue["column_name"].startswith(field) for issue in report["issues"])


def test_required_field_absent_and_duplicate_ids_fail(setup):
    row = dict(setup[2]); row.pop("count")
    assert check(setup, [row])["status"] == "FAIL"
    assert any("Duplicate" in i["message"] for i in check(setup, [setup[2], setup[2]])["issues"])


@pytest.mark.parametrize("payload", [[], {"records": []}, [42], "wrong"])
def test_invalid_or_empty_record_collections_fail(setup, payload):
    assert check(setup, payload)["status"] == "FAIL"


def test_malformed_json_and_missing_configuration_write_failure_report(setup):
    setup[1].write_text('{invalid')
    assert check(setup)["status"] == "FAIL"
    setup[1].write_text(json.dumps([setup[2]]))
    (setup[0] / "config/sot_feature_rules/watch.json").unlink()
    assert check(setup)["status"] == "FAIL"


def test_cannot_overwrite_input_with_report(setup):
    with pytest.raises(ValueError, match="overwrite"):
        check_sot_json(setup[1], setup[1], project=setup[0])


def test_cli_never_starts_qa_after_failure(setup, monkeypatch):
    setup[1].write_text('[{"asset_type":"Watch"}]')
    monkeypatch.setattr(confirm_sot_json.subprocess, "run", lambda *a, **k: pytest.fail("QA started after SOT failure"))
    assert confirm_sot_json.main(["--input", str(setup[1]), "--project", str(setup[0]), "--output", str(setup[3])]) == 1


def test_cli_pass_triggers_same_file_db_qa_and_propagates_qa_failure(setup, monkeypatch):
    calls = []
    def run(command, **kwargs):
        calls.append(command)
        output = Path(command[command.index("--output") + 1]); output.mkdir(parents=True)
        (output / "run_summary.csv").write_text("status\nFAILED\n")
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(confirm_sot_json.subprocess, "run", run)
    assert confirm_sot_json.main(["--input", str(setup[1]), "--project", str(setup[0]), "--output", str(setup[3])]) == 1
    assert calls[0][calls[0].index("--file") + 1] == str(setup[1].resolve())
    assert calls[0][calls[0].index("--mode") + 1] == "check"


def test_bridge_sot_failure_skips_database_connection(setup, monkeypatch):
    project, source, row, output = setup
    source.write_text(json.dumps([{**row, "count": "wrong"}]))
    spec = importlib.util.spec_from_file_location("sot_bridge_test", WORKSPACE / "barkr-qa-portal/bridge/qa_bridge.py")
    bridge = importlib.util.module_from_spec(spec); spec.loader.exec_module(bridge)
    monkeypatch.syspath_prepend(str(WORKSPACE / "barkr-database-qa"))
    monkeypatch.chdir(WORKSPACE)
    from src import database
    monkeypatch.setattr(database, "connect", lambda *a: pytest.fail("Database connected after SOT failure"))
    events = []
    monkeypatch.setattr(bridge, "emit", lambda kind, **data: events.append({"type": kind, **data}))
    bridge.run(SimpleNamespace(project=str(project), output=str(output.parent / "artifacts"), file=str(source), asset="all", mode="check", limit=None, run_id="SOT-TEST"))
    assert events[-1]["status"] == "FAILED"
    assert {"type": "stage", "name": "qa", "status": "SKIPPED", "message": "SOT validation failed"} in events


def test_bridge_sot_pass_starts_read_only_db_qa(setup, monkeypatch):
    project, source, row, output = setup
    spec = importlib.util.spec_from_file_location("sot_bridge_pass", WORKSPACE / "barkr-qa-portal/bridge/qa_bridge.py")
    bridge = importlib.util.module_from_spec(spec); spec.loader.exec_module(bridge)
    monkeypatch.syspath_prepend(str(WORKSPACE / "barkr-database-qa"))
    monkeypatch.chdir(WORKSPACE)
    from src import database, db_verifier
    sessions = []
    conn = SimpleNamespace(info=SimpleNamespace(dbname="test"), set_session=lambda **s: sessions.append(s), rollback=lambda: None, close=lambda: None)
    monkeypatch.setattr(database, "load_config", lambda *a: SimpleNamespace(dbname="test"))
    monkeypatch.setattr(database, "connect", lambda *a: conn)
    monkeypatch.setattr(db_verifier, "verify_batches", lambda *a: SimpleNamespace(rows=[{"status": "PASS"}], queries=[], records_found=1, missing_records=0))
    events = []
    monkeypatch.setattr(bridge, "emit", lambda kind, **data: events.append({"type": kind, **data}))
    bridge.run(SimpleNamespace(project=str(project), output=str(output.parent / "artifacts"), file=str(source), asset="all", mode="check", limit=None, run_id="SOT-PASS"))
    assert events[-1]["status"] == "PASSED"
    assert sessions == [{"readonly": True, "autocommit": False}]
