import copy
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src import db_pipeline, db_verifier, local_loader, main as cli
from src.input_validator import InputBatch, load_and_validate_input_file
from src.source_selection import print_source_inventory, records_grouped_by_source, select_source_batches
from src.verified_report import write_verified_report


def batch(name, sources):
    return InputBatch(Path(name), tuple({"ID": f"{name}-{i}", "asset_type": "Artwork", "source_name": source}
                                     for i, source in enumerate(sources)), {"Artwork": len(sources)})


def test_inventory_and_individual_quotas_are_shared_across_files(monkeypatch, capsys):
    batches = [batch("one.json", ["A", "B", "A", "B"]), batch("two.json", ["B", "A", "C"])]
    before = copy.deepcopy(batches)
    totals = print_source_inventory(batches)
    answers = iter(["invalid", "-1", "2", "1", "0"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    selected = select_source_batches(batches, totals, prompt=True)
    assert [[row["ID"] for row in item.records] for item in selected] == [["one.json-0", "one.json-1", "one.json-2"]]
    assert [row["source_name"] for row in records_grouped_by_source(selected)] == ["A", "A", "B"]
    assert selected[0].source_record_indices == (1, 2, 3)
    output = capsys.readouterr().out
    assert "one.json: 2 distinct source_name values, 4 listings" in output
    assert "two.json: 3 distinct source_name values, 3 listings" in output
    assert "B: 1 of 3" in output
    assert batches == before


def test_79_per_source_loads_source_completely_before_next_source(monkeypatch):
    batches = [batch("one.json", ["A", "B"] * 100), batch("two.json", ["B", "A"] * 100)]
    selected = select_source_batches(batches, print_source_inventory(batches), limit=79)
    loaded = []
    conn = SimpleNamespace(commit=Mock(), rollback=Mock())
    monkeypatch.setattr(local_loader, "_record_existed", lambda *_: False)
    monkeypatch.setattr(local_loader, "_load_record", lambda _conn, record: loaded.append(record["source_name"]))
    stats = local_loader.load_batches(conn, selected, Mock(), group_by_source=True)
    assert loaded == ["A"] * 79 + ["B"] * 79
    assert stats.inserted_records == 158
    assert stats.failed_records == 0
    assert conn.commit.call_count == 158
    conn.rollback.assert_not_called()


def test_all_legacy_and_missing_sources_and_available_count_cap():
    records = ({"ID": "a", "asset_type": "Artwork", "auction_house": "Legacy"},
               {"ID": "b", "asset_type": "Artwork", "source_name": " New "},
               {"ID": "c", "asset_type": "Artwork", "source_name": None})
    batches = [InputBatch(Path("sample.json"), records, {"Artwork": 3})]
    totals = print_source_inventory(batches)
    assert dict(totals) == {"Legacy": 1, "New": 1, None: 1}
    assert select_source_batches(batches, totals, limit=50)[0].records == records
    assert select_source_batches(batches, totals, limit=None)[0].records == records


def test_source_prompt_all_and_empty_mean_all_and_eof_cancels(monkeypatch):
    batches = [batch("one.json", ["A", "A", "B"])]
    totals = print_source_inventory(batches)
    answers = iter(["all", ""])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    assert select_source_batches(batches, totals, prompt=True)[0].records == batches[0].records
    def eof(*_):
        raise EOFError()
    monkeypatch.setattr("builtins.input", eof)
    with pytest.raises(SystemExit, match="before database connection"):
        select_source_batches(batches, totals, prompt=True)


def test_cli_per_source_flag_needs_no_prompt_and_keeps_total_limit_separate(monkeypatch):
    monkeypatch.setattr(cli, "load_config", lambda *_: None)
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("Unexpected prompt"))
    captured = []
    monkeypatch.setattr(cli, "run_db_qa_pipeline", lambda options: captured.append(options) or 0)
    for count, expected in [("79", 79), ("all", None)]:
        monkeypatch.setattr(cli.sys, "argv", ["main.py", "--mode", "seed-and-verify", "--limit-per-source", count])
        assert cli.main() == 0
        assert captured[-1].select_by_source
        assert captured[-1].per_source_limit == expected
        assert captured[-1].listing_limit is None
        assert not captured[-1].prompt_source_limits
    for arguments in (["--limit", "5", "--limit-per-source", "79"],
                      ["--qa-source", "google-cloud", "--limit-per-source", "79"]):
        monkeypatch.setattr(cli.sys, "argv", ["main.py", *arguments])
        with pytest.raises(SystemExit) as error:
            cli.main()
        assert error.value.code == 2


def test_pipeline_prompts_before_connecting_and_loads_verifies_reports_only_selection(tmp_path, monkeypatch):
    source = tmp_path / "artwork.json"
    source.write_text(json.dumps(list(batch("input", ["A", "B", "A", "B", "A", "B"]).records)))
    before = source.read_bytes()
    answers = iter(["2", "1"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    monkeypatch.setattr(db_pipeline, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(db_pipeline, "_create_report_run_dir", lambda *_: tmp_path)
    monkeypatch.setattr(db_pipeline, "load_config", lambda *_: SimpleNamespace(dbname="test"))
    monkeypatch.setattr(db_pipeline, "connect", lambda *_: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(db_pipeline, "_local_selective_schema_mode", lambda: False)
    monkeypatch.setattr(db_pipeline, "ensure_barkr_schema", lambda *_: SimpleNamespace(
        coverage=SimpleNamespace(existing_tables=(), is_ready=True), initialized=False))
    monkeypatch.setattr(db_pipeline, "_allow_local_seed", lambda: True)
    captured = {}
    def load(_conn, batches, *_args, **kwargs):
        assert kwargs["group_by_source"] is True
        captured["loaded"] = [row["ID"] for row in records_grouped_by_source(batches)]
        return SimpleNamespace(inserted_records=3, reused_records=0, failed_records=0)
    def verify(_conn, batches):
        captured["verified"] = [row["ID"] for item in batches for row in item.records]
        return SimpleNamespace(rows=[{"status": "PASS"}], records_found=3, missing_records=0, queries=[])
    monkeypatch.setattr(db_pipeline, "load_batches", load)
    monkeypatch.setattr(db_pipeline, "verify_batches", verify)
    monkeypatch.setattr(db_pipeline, "_write_verification_reports", lambda batches, *_args, **_kwargs:
                        captured.update(reported=[row["ID"] for item in batches for row in item.records]))
    monkeypatch.setattr(db_pipeline, "_archive_successful_inputs", lambda *_: pytest.fail("Keep sampled input"))
    options = db_pipeline.PipelineOptions("seed-and-verify", input_files=(source,), select_by_source=True, prompt_source_limits=True)
    assert db_pipeline.run_db_qa_pipeline(options) == 0
    assert captured["loaded"] == ["input-0", "input-2", "input-1"]
    assert set(captured["loaded"]) == set(captured["verified"]) == set(captured["reported"])
    assert source.read_bytes() == before


def test_skipping_every_source_does_not_connect(tmp_path, monkeypatch):
    source = tmp_path / "artwork.json"
    source.write_text(json.dumps(list(batch("input", ["A", "B"]).records)))
    monkeypatch.setattr(db_pipeline, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(db_pipeline, "connect", lambda *_: pytest.fail("No selected records"))
    options = db_pipeline.PipelineOptions("seed-and-verify", input_files=(source,), select_by_source=True, per_source_limit=0)
    assert db_pipeline.run_db_qa_pipeline(options) == 0


def test_sampling_preserves_original_source_json_locator_after_asset_filtering(tmp_path):
    path = tmp_path / "mixed.json"
    path.write_text(json.dumps([
        {"ID": "watch", "asset_type": "Watch", "source_name": "A"},
        {"ID": "art-1", "asset_type": "Artwork", "source_name": "A"},
        {"ID": "art-2", "asset_type": "Artwork", "source_name": "A"},
        {"ID": "art-3", "asset_type": "Artwork", "source_name": "B"},
    ]))
    filtered = db_pipeline._filter_batch(load_and_validate_input_file(path), ("artwork",))
    selected = select_source_batches([filtered], print_source_inventory([filtered]), limit=1)[0]
    assert selected.source_record_indices == (2, 4)
    rows = [{"qa_run_id": "run", "record_index": i, "json_id": record["ID"], "status": "PASS"}
            for i, record in enumerate(selected.records, 1)]
    db_verifier._attach_batch_source_evidence(rows, selected)
    public = [db_pipeline._format_qa_result(row) for row in rows]
    assert [row["source_locator"]["json_path"] for row in public] == ["$[1]", "$[3]"]
    output = tmp_path / "verified.json"
    write_verified_report(output, path.name, selected.records, rows, {"overall_status": "PASS"})
    report = json.loads(output.read_text())
    assert [record["source_locator"]["json_path"] for record in report["records"]] == ["$[1]", "$[3]"]


def test_load_failure_is_reported_without_loading_replacements_or_exceeding_quota(monkeypatch):
    batches = [batch("one.json", ["A", "B", "A", "B"])]
    selected = select_source_batches(batches, print_source_inventory(batches), limit=1)
    attempted = []
    def load(_conn, record):
        attempted.append(record["source_name"])
        if record["source_name"] == "A":
            raise ValueError("Invalid selected record")
    monkeypatch.setattr(local_loader, "_record_existed", lambda *_: False)
    monkeypatch.setattr(local_loader, "_load_record", load)
    conn = SimpleNamespace(commit=Mock(), rollback=Mock())
    stats = local_loader.load_batches(conn, selected, Mock(), group_by_source=True)
    assert attempted == ["A", "B"]
    assert stats.failed_records == 1 and stats.inserted_records == 1
    conn.rollback.assert_called_once()
