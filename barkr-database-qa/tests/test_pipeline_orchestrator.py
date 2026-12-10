import json
import shutil
from pathlib import Path

from src.pipeline_orchestrator import (
    LOAD_BLOCKED_BY_QA,
    LOADER_FAILED,
    LOADER_SUCCESS,
    LoaderResult,
    run_gated_pipeline,
)


def _write_rules(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "global_rules": {"required_fields": True},
                "status_policy": {
                    "critical_if_any_critical": True,
                    "fail_if_any_error": True,
                    "warning_if_any_warning": True,
                },
                "severities": {"required_field": "ERROR"},
                "table_rules": {
                    "bonhams_artwork": {
                        "id": {"rules": ["required"]},
                        "artwork_title": {"rules": ["required"]},
                    }
                },
            }
        ),
        encoding="utf-8",
    )


def _write_valid_input(path: Path) -> str:
    content = json.dumps([{"id": "record-1", "artwork_title": "Self-Portrait"}])
    path.write_text(content, encoding="utf-8")
    return content


def _run_pipeline(tmp_path: Path, json_file: Path, loader_runner, *, force: bool = False) -> dict:
    rules_path = tmp_path / "qa_rules.json"
    _write_rules(rules_path)
    return run_gated_pipeline(
        json_file,
        rules_path=rules_path,
        loader_runner=loader_runner,
        report_dir=tmp_path / "reports",
        notification_dir=tmp_path / "notifications",
        pipeline_report_dir=tmp_path / "pipeline_reports",
        state_file=tmp_path / "state" / "processed_files.json",
        force=force,
    )


def test_valid_json_qa_pass_loader_executes_database_load_succeeds(tmp_path: Path):
    json_file = tmp_path / "bonhams_artwork.json"
    _write_valid_input(json_file)
    calls = []

    def loader_runner(path: Path, mode: str) -> LoaderResult:
        calls.append((path, mode))
        return LoaderResult(0, "Inserted: 1\n", "")

    result = _run_pipeline(tmp_path, json_file, loader_runner)

    assert result["qa_status"] == "PASS"
    assert result["loader_status"] == "SUCCESS"
    assert result["database_load"] == "COMPLETED"
    assert result["pipeline_status"] == LOADER_SUCCESS
    assert calls == [(json_file.resolve(), "INSERT_ONLY")]
    assert Path(result["pipeline_report"]).exists()


def test_invalid_data_qa_fail_loader_is_not_executed(tmp_path: Path):
    json_file = tmp_path / "bonhams_artwork.json"
    json_file.write_text(json.dumps([{"id": "record-1", "artwork_title": ""}]), encoding="utf-8")

    def loader_runner(path: Path, mode: str) -> LoaderResult:
        raise AssertionError("loader must not run after QA failure")

    result = _run_pipeline(tmp_path, json_file, loader_runner)

    assert result["qa_status"] == "FAIL"
    assert result["loader_status"] == "NOT_STARTED"
    assert result["database_load"] == "BLOCKED"
    assert result["pipeline_status"] == LOAD_BLOCKED_BY_QA
    assert result["reason"] == "QA validation failed"
    assert json_file.exists()


def test_qa_pass_loader_validation_fails_database_load_failed(tmp_path: Path):
    json_file = tmp_path / "bonhams_artwork.json"
    _write_valid_input(json_file)

    def loader_runner(path: Path, mode: str) -> LoaderResult:
        return LoaderResult(1, "", "schema validation failed")

    result = _run_pipeline(tmp_path, json_file, loader_runner)

    assert result["qa_status"] == "PASS"
    assert result["loader_status"] == "FAILED"
    assert result["database_load"] == "FAILED"
    assert result["pipeline_status"] == LOADER_FAILED
    assert result["reason"] == "Loader/database error"
    assert json_file.exists()


def test_qa_pass_loader_succeeds_file_is_archived_successfully(tmp_path: Path):
    json_file = tmp_path / "bonhams_artwork.json"
    _write_valid_input(json_file)
    archive_dir = tmp_path / "processed" / "run-1"

    def loader_runner(path: Path, mode: str) -> LoaderResult:
        archive_dir.mkdir(parents=True)
        shutil.move(str(path), str(archive_dir / path.name))
        return LoaderResult(0, "Inserted: 1\n", "")

    result = _run_pipeline(tmp_path, json_file, loader_runner)

    assert result["pipeline_status"] == LOADER_SUCCESS
    assert not json_file.exists()
    assert (archive_dir / "bonhams_artwork.json").exists()


def test_same_file_processed_twice_duplicate_processing_is_prevented(tmp_path: Path):
    json_file = tmp_path / "bonhams_artwork.json"
    original_content = _write_valid_input(json_file)
    calls = []

    def loader_runner(path: Path, mode: str) -> LoaderResult:
        calls.append(path)
        return LoaderResult(0, "Inserted: 1\n", "")

    first = _run_pipeline(tmp_path, json_file, loader_runner)
    json_file.write_text(original_content, encoding="utf-8")
    second = _run_pipeline(tmp_path, json_file, loader_runner)

    assert first["pipeline_status"] == LOADER_SUCCESS
    assert second["duplicate_processing_prevented"] is True
    assert second["loader_status"] == "NOT_STARTED"
    assert second["database_load"] == "ALREADY_COMPLETED"
    assert calls == [json_file.resolve()]
