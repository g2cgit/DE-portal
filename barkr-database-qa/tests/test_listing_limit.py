import argparse
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src import db_pipeline, main as cli
from src.input_validator import InputBatch


def batch(path, count, start=0):
    return InputBatch(Path(path), tuple({"ID": str(i), "asset_type": "Artwork"} for i in range(start, start + count)), {"Artwork": count})


@pytest.mark.parametrize("text,expected", [("50", 50), (" 10 ", 10), ("all", None), ("ALL", None)])
def test_parse_limit(text, expected):
    assert cli._parse_listing_limit(text) == expected


@pytest.mark.parametrize("text", ["0", "-5", "2.5", "many"])
def test_reject_invalid_limit(text):
    with pytest.raises(argparse.ArgumentTypeError):
        cli._parse_listing_limit(text)


def test_limit_is_shared_across_files_and_preserves_original_batches():
    original = [batch("first.json", 3), batch("second.json", 4, 3), batch("third.json", 5, 7)]
    selected = db_pipeline._limit_batches(original, 5)
    assert [len(item.records) for item in selected] == [3, 2]
    assert selected[1].asset_type_counts == {"Artwork": 2}
    assert [len(item.records) for item in original] == [3, 4, 5]
    assert db_pipeline._limit_batches(original, None) is original
    assert sum(len(item.records) for item in db_pipeline._limit_batches(original, 50)) == 12


@pytest.mark.parametrize("limit", [50, None])
def test_interactive_main_defers_source_counts_until_input_is_read(monkeypatch, limit):
    answers = iter(["1", "1"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    monkeypatch.setattr(cli.sys, "argv", ["main.py"])
    monkeypatch.setattr(cli, "load_config", lambda *_: None)
    monkeypatch.setattr(cli, "_prompt_input_files", lambda *_: (Path("chosen.json"),))
    captured = []
    monkeypatch.setattr(cli, "run_db_qa_pipeline", lambda options: captured.append(options) or 0)
    assert cli.main() == 0
    assert captured[0].listing_limit is None
    assert captured[0].select_by_source
    assert captured[0].prompt_source_limits
    assert captured[0].asset_types == ("artwork",)
    assert captured[0].input_files == (Path("chosen.json"),)


def test_command_line_limit_needs_no_prompts(monkeypatch):
    monkeypatch.setattr(cli.sys, "argv", ["main.py", "--qa-source", "local", "--asset-type", "artwork", "--mode", "seed-and-verify", "--limit", "50"])
    monkeypatch.setattr(cli, "load_config", lambda *_: None)
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("Unexpected prompt"))
    captured = []
    monkeypatch.setattr(cli, "run_db_qa_pipeline", lambda options: captured.append(options) or 0)
    assert cli.main() == 0
    assert captured[0].listing_limit == 50
    assert captured[0].mode == "seed-and-verify"


def test_interactive_exit_does_not_ask_for_limit(monkeypatch):
    answers = iter(["4"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    monkeypatch.setattr(cli.sys, "argv", ["main.py"])
    monkeypatch.setattr(cli, "load_config", lambda *_: None)
    assert cli.main() == 0


def test_invalid_prompt_retries(monkeypatch):
    answers = iter(["0", "-2", "abc", "50"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    assert cli._prompt_listing_limit() == 50


def test_local_pipeline_loads_and_reports_only_selected_records_and_keeps_input(tmp_path, monkeypatch):
    source = tmp_path / "artwork.json"
    source.write_text(json.dumps(list(batch("unused", 100).records)))
    original = source.read_bytes()
    captured = {}
    connection = SimpleNamespace(close=lambda: None)
    monkeypatch.setattr(db_pipeline, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(db_pipeline, "_create_report_run_dir", lambda *_: tmp_path)
    monkeypatch.setattr(db_pipeline, "load_config", lambda *_: SimpleNamespace(dbname="test"))
    monkeypatch.setattr(db_pipeline, "connect", lambda *_: connection)
    monkeypatch.setattr(db_pipeline, "_local_selective_schema_mode", lambda: False)
    monkeypatch.setattr(db_pipeline, "ensure_barkr_schema", lambda *_: SimpleNamespace(coverage=SimpleNamespace(existing_tables=(), is_ready=True), initialized=False))
    monkeypatch.setattr(db_pipeline, "_allow_local_seed", lambda: True)
    def load(_conn, batches, *_args, **_kwargs):
        captured["loaded"] = sum(len(item.records) for item in batches)
        return SimpleNamespace(inserted_records=captured["loaded"], reused_records=0, failed_records=0)
    def verify(_conn, batches):
        captured["verified"] = sum(len(item.records) for item in batches)
        return SimpleNamespace(rows=[{"status": "PASS"}], records_found=captured["verified"], missing_records=0, queries=[])
    monkeypatch.setattr(db_pipeline, "load_batches", load)
    monkeypatch.setattr(db_pipeline, "verify_batches", verify)
    monkeypatch.setattr(db_pipeline, "_write_verification_reports", lambda batches, *_args, **_kwargs: captured.update(reported=sum(len(item.records) for item in batches)))
    monkeypatch.setattr(db_pipeline, "_archive_successful_inputs", lambda *_: pytest.fail("Limited source must not be archived"))
    options = db_pipeline.PipelineOptions("seed-and-verify", input_dir=tmp_path, asset_types=("artwork",), listing_limit=50)
    assert db_pipeline.run_db_qa_pipeline(options) == 0
    assert captured == {"loaded": 50, "verified": 50, "reported": 50}
    assert source.read_bytes() == original


def readonly_setup(monkeypatch, tmp_path):
    conn = SimpleNamespace(close=lambda: None, set_session=lambda **_: None)
    monkeypatch.setattr(db_pipeline, "_create_report_run_dir", lambda *_: tmp_path)
    monkeypatch.setattr(db_pipeline, "load_config", lambda *_: SimpleNamespace(dbname="test", qa_source_mode="READ_ONLY"))
    monkeypatch.setattr(db_pipeline, "connect", lambda *_: conn)
    monkeypatch.setattr(db_pipeline, "required_tables_for_asset_types", lambda *_args, **_kwargs: ("AssetProcessing",))
    monkeypatch.setattr(db_pipeline, "_resolve_table_names", lambda *_: {"AssetProcessing": "AssetProcessing"})
    monkeypatch.setattr(db_pipeline, "_write_verification_reports", lambda *_args, **_kwargs: None)
    captured = []
    def verify(_conn, batches):
        captured.extend(batches)
        return SimpleNamespace(rows=[{"status": "PASS"}], records_found=sum(len(item.records) for item in batches), missing_records=0, queries=[])
    monkeypatch.setattr(db_pipeline, "verify_batches", verify)
    return captured


def test_database_qa_applies_limit(tmp_path, monkeypatch):
    captured = readonly_setup(monkeypatch, tmp_path)
    monkeypatch.setattr(db_pipeline, "discover_cloud_records", lambda *_: list(batch("cloud", 100).records))
    options = db_pipeline.PipelineOptions("verify-only", qa_source="google-cloud", asset_types=("artwork",), listing_limit=5)
    assert db_pipeline._run_google_cloud_qa(options, SimpleNamespace()) == 0
    assert len(captured[0].records) == 5
    assert not captured[0].source_available


def test_check_json_limit_is_shared_across_files(tmp_path, monkeypatch):
    for name, count, start in [("artwork_a.json", 3, 0), ("artwork_b.json", 4, 3)]:
        (tmp_path / name).write_text(json.dumps(list(batch(name, count, start).records)))
    captured = readonly_setup(monkeypatch, tmp_path)
    options = db_pipeline.PipelineOptions("verify-only", qa_source="check-json", check_dir=tmp_path, asset_types=("artwork",), listing_limit=5)
    assert db_pipeline._run_check_json_cloud_qa(options, SimpleNamespace()) == 0
    assert [len(item.records) for item in captured] == [3, 2]
