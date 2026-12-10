import importlib.util
import json
import sys
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("selection,limit,expected", [(None, 2, [1, 3]), ([4, 1], None, [1, 4])])
def test_limits_and_exact_row_selection_only_dispatch_original_chosen_records(tmp_path, monkeypatch, selection, limit, expected):
    monkeypatch.syspath_prepend(str(ROOT))
    monkeypatch.syspath_prepend(str(ROOT / "barkr-database-qa"))
    from src import database
    from pushing_data_to_db import general_loader_script
    spec = importlib.util.spec_from_file_location("selection_bridge_test", ROOT / "barkr-qa-portal/bridge/qa_bridge.py")
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    records = [{"ID": "same", "asset_type": "Card", "original_row": 1},
               {"ID": "watch", "asset_type": "Watch", "original_row": 2},
               {"ID": "same", "asset_type": "Card", "original_row": 3},
               {"ID": "four", "asset_type": "Card", "original_row": 4}]
    source = tmp_path / "source.json"
    source.write_text(json.dumps(records))
    original = source.read_bytes()
    rows_file = tmp_path / "listing_rows.json"
    rows_file.write_text(json.dumps(selection))
    loaded = []
    def load(asset, path, *, result_callback):
        assert asset == "card"
        for record in json.loads(path.read_text()):
            loaded.append(record)
            result_callback({"record_id": record["ID"], "asset_type": "Card", "action": "loaded", "status": "PASS", "message": ""})
        return 0
    monkeypatch.setattr(general_loader_script, "run_loader", load)
    monkeypatch.setattr(database, "load_config", lambda *a: SimpleNamespace(host="offline", port=5544, dbname="test", user="u", password="unused"))
    events = []
    monkeypatch.setattr(bridge, "emit", lambda kind, **data: events.append({"type": kind, **data}))
    monkeypatch.chdir(tmp_path)
    bridge.run(SimpleNamespace(project=str(ROOT / "barkr-database-qa"), output=str(tmp_path / "artifacts"),
                               file=str(source), asset="card", mode="load", limit=limit,
                               listing_rows_file=str(rows_file) if selection is not None else None, run_id="RUN-SELECTION"))
    assert loaded == [records[n - 1] for n in expected]
    assert events[-1]["status"] == "PASSED"
    assert events[-1]["counts"]["records"] == 2
    assert source.read_bytes() == original


@pytest.mark.parametrize("selection", [[], [0], [2], [True], [1, 1], [1.5], None])
def test_invalid_row_selections_stop_before_opening_the_loader(tmp_path, monkeypatch, selection):
    monkeypatch.syspath_prepend(str(ROOT))
    monkeypatch.syspath_prepend(str(ROOT / "barkr-database-qa"))
    monkeypatch.syspath_prepend(str(ROOT / "barkr-qa-portal/bridge"))
    from pushing_data_to_db import general_loader_script
    from load_pipeline import run_load
    monkeypatch.setattr(general_loader_script, "run_loader", lambda *a, **k: pytest.fail("Invalid selection reached loader"))
    source = tmp_path / "source.json"
    source.write_text('[{"ID":"one","asset_type":"Card"}]')
    selected = tmp_path / "rows.json"
    selected.write_text(json.dumps(selection))
    with pytest.raises(ValueError, match="row numbers"):
        run_load(SimpleNamespace(file=str(source), output=str(tmp_path / "artifacts"), run_id="INVALID", limit=None,
                                 listing_rows_file=str(selected), asset="card"),
                 emit=None, stage=None, write_csv=None, finalize_reports=None, loader_environment=None)


@pytest.mark.parametrize("data", ["{broken", "[]"])
def test_unusable_direct_json_stops_before_loading_and_writes_failure_reports(tmp_path, data):
    source = tmp_path / "input.json"
    source.write_text(data)
    output = tmp_path / "artifacts"
    completed = subprocess.run([sys.executable, str(ROOT / "barkr-qa-portal/bridge/qa_bridge.py"),
                                "--project", str(ROOT / "barkr-database-qa"), "--output", str(output),
                                "--run-id", "RUN-BAD-JSON", "--mode", "load", "--file", str(source)],
                               capture_output=True, text=True, timeout=20)
    events = [json.loads(line) for line in completed.stdout.splitlines()]
    assert completed.returncode == 1
    assert events[-1]["type"] == "error"
    assert not any(e.get("name") in {"push", "sot", "qa", "connection"} for e in events)
    assert (output / "run_summary.csv").is_file()
    assert (output / "detailed_report.csv").is_file()


def test_loader_connection_failure_reports_unprocessed_records(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    monkeypatch.syspath_prepend(str(ROOT / "barkr-database-qa"))
    from src import database
    from pushing_data_to_db import general_loader_script

    spec = importlib.util.spec_from_file_location("direct_connection_test", ROOT / "barkr-qa-portal/bridge/qa_bridge.py")
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    events = []
    monkeypatch.setattr(bridge, "emit", lambda kind, **data: events.append({"type": kind, **data}))
    monkeypatch.setattr(database, "load_config", lambda *a: SimpleNamespace(host="offline", port=5544, dbname="selected-db", user="u", password="hidden"))

    def fail(*args, **kwargs):
        raise ConnectionError("Offline connection fixture")

    monkeypatch.setattr(general_loader_script, "run_loader", fail)
    source = tmp_path / "input.json"
    source.write_text('[{"asset_type":"Card"}]')
    monkeypatch.chdir(tmp_path)
    bridge.run(SimpleNamespace(project=str(ROOT / "barkr-database-qa"), output=str(tmp_path / "artifacts"),
                               file=str(source), asset="all", mode="load", limit=None, run_id="RUN-OFFLINE"))
    assert events[-1]["status"] == "FAILED"
    assert events[-1]["counts"]["loaded"] == 0
    assert events[-1]["counts"]["failed"] == 0
    assert events[-1]["counts"]["not_processed"] == 1
    assert "Offline connection fixture" in events[-1]["error"]
    assert any(e.get("name") == "reports" and e.get("status") == "PASSED" for e in events)


@pytest.mark.parametrize("fails", [False, True])
def test_direct_upload_skips_sot_and_qa_and_reports_actual_loading_results(tmp_path, monkeypatch, fails):
    monkeypatch.syspath_prepend(str(ROOT))
    monkeypatch.syspath_prepend(str(ROOT / "barkr-database-qa"))
    monkeypatch.chdir(tmp_path)
    from src import database, db_verifier, rule_loader
    from pushing_data_to_db import general_loader_script

    spec = importlib.util.spec_from_file_location("direct_bridge_test", ROOT / "barkr-qa-portal/bridge/qa_bridge.py")
    bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bridge)
    events = []
    monkeypatch.setattr(bridge, "emit", lambda kind, **data: events.append({"type": kind, **data}))
    monkeypatch.setattr(bridge, "sot_gate", lambda *a: pytest.fail("SOT ran during direct loading"))
    monkeypatch.setattr(rule_loader, "load_rules", lambda *a: pytest.fail("QA rules were loaded"))
    monkeypatch.setattr(db_verifier, "verify_batches", lambda *a: pytest.fail("Database QA ran"))
    monkeypatch.setattr(database, "connect", lambda *a: pytest.fail("A QA connection was opened"))
    monkeypatch.setattr(database, "load_config", lambda *a: SimpleNamespace(host="offline", port=5544, dbname="selected-db", user="u", password="hidden"))
    # These values would fail the strict SOT, but must reach the existing loader unchanged.
    records = [{"ID": "one", "asset_type": "Card", "player": None, "series": None, "asset_price": [{"amount": 100}]},
               {"ID": "duplicate", "asset_type": "Card"}, {"ID": "three", "asset_type": "Card"}]
    source = tmp_path / "cards.json"
    source.write_text(json.dumps(records))
    original = source.read_bytes()

    def load(asset, path, *, result_callback):
        assert asset == "card"
        assert json.loads(path.read_text()) == records
        for record, action in zip(records, ["loaded", "skipped", "failed" if fails else "loaded"]):
            result_callback({"record_id": record["ID"], "asset_type": "Card", "action": action,
                             "status": "FAIL" if action == "failed" else "PASS", "message": "Actual loader error" if action == "failed" else ""})
        return int(fails)

    monkeypatch.setattr(general_loader_script, "run_loader", load)
    output = tmp_path / "artifacts"
    bridge.run(SimpleNamespace(project=str(ROOT / "barkr-database-qa"), output=str(output), file=str(source),
                               asset="all", mode="load", limit=None, run_id="RUN-DIRECT"))
    result = events[-1]
    assert result["status"] == ("FAILED" if fails else "PASSED")
    assert result["counts"]["loaded"] == (1 if fails else 2)
    assert result["counts"]["skipped"] == 1
    assert result["counts"]["failed"] == int(fails)
    assert result["counts"]["checks"] == 0
    assert result["counts"]["not_processed"] == 0
    assert not any(e.get("name") in {"sot", "qa", "connection"} for e in events)
    assert (output / "run_summary.csv").is_file() and (output / "detailed_report.csv").is_file()
    assert not (output / "sot_report.json").exists()
    assert source.read_bytes() == original
    assert {"type": "database", "name": "selected-db"} in events


@pytest.mark.parametrize("asset", ["artwork", "car", "card", "gpu", "jet", "jewelry", "memorabilia", "watch"])
def test_real_asset_loaders_report_commits_duplicates_and_rolled_back_failures(tmp_path, monkeypatch, asset):
    monkeypatch.syspath_prepend(str(ROOT))
    module = __import__(f"pushing_data_to_db.loader.barkr_{asset}_db_loader", fromlist=["main"])
    source = tmp_path / "input.json"
    source.write_text(json.dumps([{"ID": "loaded"}, {"ID": "duplicate"}, {"ID": "failed"}]))
    from contextlib import nullcontext
    calls = []
    conn = SimpleNamespace(cursor=lambda: nullcontext(object()), commit=lambda: calls.append("commit"),
                           rollback=lambda: calls.append("rollback"), close=lambda: calls.append("close"))
    monkeypatch.setattr(module, "connect_db", lambda: conn)

    def load_record(cursor, record):
        if record["ID"] == "failed":
            raise ValueError("Rejected by actual loading logic")
        return ("skipped" if record["ID"] == "duplicate" else "loaded", "listing-id")

    monkeypatch.setattr(module, "load_record", load_record)
    results = []
    assert module.main(source, result_callback=results.append) == 1
    assert [r["action"] for r in results] == ["loaded", "skipped", "failed"]
    assert [r["status"] for r in results] == ["PASS", "PASS", "FAIL"]
    assert "Rejected by actual loading logic" in results[-1]["message"]
    assert calls == ["commit", "commit", "rollback", "close"]
