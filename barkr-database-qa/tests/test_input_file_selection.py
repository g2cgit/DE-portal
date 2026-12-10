import json
from pathlib import Path

import pytest

from src import db_pipeline, main as cli


@pytest.mark.parametrize("file_choice,expected_names", [("1", ("a.json",)), ("2", ("b.json",)), ("3", ())])
def test_interactive_order_and_file_choice(tmp_path, monkeypatch, file_choice, expected_names):
    for name in ("b.json", "a.json"):
        (tmp_path / name).write_text("[]")
    monkeypatch.setattr(cli, "INPUT_DIR", tmp_path)
    monkeypatch.setattr(cli, "load_config", lambda *_: None)
    monkeypatch.setattr(cli.sys, "argv", ["main.py"])
    answers = iter(["1", "4", file_choice])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    captured = []
    monkeypatch.setattr(cli, "run_db_qa_pipeline", lambda options: captured.append(options) or 0)
    assert cli.main() == 0
    assert captured[0].asset_types == ("jewelry",)
    assert tuple(path.name for path in captured[0].input_files) == expected_names
    assert captured[0].listing_limit is None
    assert captured[0].prompt_source_limits
    assert list(answers) == []


def test_command_line_file_paths_need_no_prompts(monkeypatch):
    monkeypatch.setattr(cli.sys, "argv", ["main.py", "--input-file", "input/a.json", "--input-file", "input/b.json", "--limit", "50"])
    monkeypatch.setattr(cli, "load_config", lambda *_: None)
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("Unexpected prompt"))
    captured = []
    monkeypatch.setattr(cli, "run_db_qa_pipeline", lambda options: captured.append(options) or 0)
    assert cli.main() == 0
    assert captured[0].input_files == (Path("input/a.json"), Path("input/b.json"))


def test_pipeline_only_reads_selected_file(tmp_path, monkeypatch):
    selected = tmp_path / "selected.json"
    selected.write_text(json.dumps([{"ID": "chosen", "asset_type": "Artwork"}]))
    (tmp_path / "unselected.json").write_text("malformed JSON")
    monkeypatch.setattr(db_pipeline, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(db_pipeline, "_create_report_run_dir", lambda *_: tmp_path)
    monkeypatch.setattr(db_pipeline, "connect", lambda *_: pytest.fail("Dry run must not connect"))
    captured = []
    monkeypatch.setattr(db_pipeline, "_write_dry_run_reports", lambda batches, *_: captured.extend(batches))
    options = db_pipeline.PipelineOptions("verify-only", input_dir=tmp_path, input_files=(selected,), dry_run=True)
    assert db_pipeline.run_db_qa_pipeline(options) == 0
    assert [batch.path for batch in captured] == [selected]
    assert captured[0].records[0]["ID"] == "chosen"
    assert selected.is_file()


def test_pipeline_defaults_to_all_input_files(tmp_path, monkeypatch):
    for name in ("a.json", "b.json"):
        (tmp_path / name).write_text(json.dumps([{"ID": name, "asset_type": "Artwork"}]))
    monkeypatch.setattr(db_pipeline, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(db_pipeline, "_create_report_run_dir", lambda *_: tmp_path)
    monkeypatch.setattr(db_pipeline, "connect", lambda *_: pytest.fail("Dry run must not connect"))
    captured = []
    monkeypatch.setattr(db_pipeline, "_write_dry_run_reports", lambda batches, *_: captured.extend(batches))
    assert db_pipeline.run_db_qa_pipeline(db_pipeline.PipelineOptions("verify-only", input_dir=tmp_path, dry_run=True)) == 0
    assert [batch.path.name for batch in captured] == ["a.json", "b.json"]


@pytest.mark.parametrize("name", ["missing.json", "file.txt"])
def test_invalid_selected_path_fails_before_database_connection(tmp_path, monkeypatch, name):
    monkeypatch.setattr(db_pipeline, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(db_pipeline, "connect", lambda *_: pytest.fail("Invalid input must not connect"))
    path = tmp_path / name
    if name.endswith(".txt"):
        path.write_text("[]")
    assert db_pipeline.run_db_qa_pipeline(db_pipeline.PipelineOptions("verify-only", input_files=(path,))) == 1


@pytest.mark.parametrize("source", ["check-json", "google-cloud"])
def test_nonlocal_source_rejects_file_option(monkeypatch, source):
    monkeypatch.setattr(cli, "load_config", lambda *_: None)
    monkeypatch.setattr(cli.sys, "argv", ["main.py", "--qa-source", source, "--input-file", "a.json"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
