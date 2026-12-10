import argparse
import hashlib
import json
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .file_qa_engine import run_file_qa
from .file_source import load_json_file
from .logger import setup_logger
from .notification import ConsoleNotificationService, write_notification_summary
from .qa_engine import build_summary
from .report_generator import write_report
from .rule_loader import load_rules


PROJECT_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = PROJECT_ROOT.parent
LOADER_ROOT = WORKSPACE_ROOT / "barkr-json-loader"
CONFIG_DIR = PROJECT_ROOT / "config"
REPORT_DIR = PROJECT_ROOT / "reports"
PIPELINE_REPORT_DIR = PROJECT_ROOT / "pipeline_reports"
STATE_DIR = PROJECT_ROOT / "pipeline_state"
STATE_FILE = STATE_DIR / "processed_files.json"
LOG_DIR = PROJECT_ROOT / "logs"
NOTIFICATION_DIR = PROJECT_ROOT / "notifications"
INPUT_DIR = PROJECT_ROOT / "input"

QA_PASS = "QA_PASS"
QA_FAIL = "QA_FAIL"
LOADER_STARTED = "LOADER_STARTED"
LOADER_SUCCESS = "LOADER_SUCCESS"
LOADER_FAILED = "LOADER_FAILED"
LOAD_BLOCKED_BY_QA = "LOAD_BLOCKED_BY_QA"


@dataclass
class LoaderResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""


LoaderRunner = Callable[[Path, str], LoaderResult]


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Barkr Automated Database QA as a gate before JSON loading.")
    parser.add_argument("file", type=Path, nargs="?", help="JSON file to validate and load only after QA PASS.")
    parser.add_argument("--input-dir", type=Path, default=INPUT_DIR, help="Folder to scan when no file is provided.")
    parser.add_argument("--mode", choices=["INSERT_ONLY", "UPSERT"], default="INSERT_ONLY", help="Loader duplicate primary-key handling.")
    parser.add_argument("--rules", type=Path, default=CONFIG_DIR / "qa_rules.json", help="Path to QA rules JSON.")
    parser.add_argument("--force", action="store_true", help="Allow loading a file hash that was previously loaded successfully.")
    args = parser.parse_args()

    json_file = args.file or discover_new_json_file(args.input_dir, force=args.force)
    if not json_file:
        print(f"No new JSON files found in {args.input_dir}")
        return 0

    result = run_gated_pipeline(json_file, rules_path=args.rules, mode=args.mode, force=args.force)
    return 0 if result["database_load"] in {"COMPLETED", "ALREADY_COMPLETED"} else 1


def discover_new_json_file(input_dir: Path = INPUT_DIR, *, force: bool = False, state_file: Path = STATE_FILE) -> Path | None:
    if not input_dir.exists():
        return None
    state = _load_state(state_file)
    for path in sorted(candidate for candidate in input_dir.glob("*.json") if candidate.is_file() and not candidate.name.startswith(".")):
        if force:
            return path
        file_hash = _sha256(path)
        if state.get(file_hash, {}).get("pipeline_status") != LOADER_SUCCESS:
            return path
    return None


def run_gated_pipeline(
    json_file: Path,
    *,
    rules_path: Path = CONFIG_DIR / "qa_rules.json",
    mode: str = "INSERT_ONLY",
    force: bool = False,
    loader_runner: LoaderRunner | None = None,
    report_dir: Path = REPORT_DIR,
    notification_dir: Path = NOTIFICATION_DIR,
    pipeline_report_dir: Path = PIPELINE_REPORT_DIR,
    state_file: Path = STATE_FILE,
) -> dict:
    logger = setup_logger(LOG_DIR)
    source_path = json_file.resolve()
    file_hash = _sha256(source_path)
    state = _load_state(state_file)

    previous = state.get(file_hash)
    if previous and previous.get("pipeline_status") == LOADER_SUCCESS and not force:
        report = {
            "file": source_path.name,
            "file_path": str(source_path),
            "file_sha256": file_hash,
            "qa_status": previous.get("qa_status", "PASS"),
            "qa_result_status": previous.get("qa_result_status", previous.get("qa_status", "PASS")),
            "loader_status": "NOT_STARTED",
            "database_load": "ALREADY_COMPLETED",
            "pipeline_status": LOADER_SUCCESS,
            "duplicate_processing_prevented": True,
            "reason": "File already passed QA and loaded successfully. Re-run with --force to load again.",
            "previous_run": previous,
        }
        report["pipeline_report"] = str(_write_standalone_pipeline_report(pipeline_report_dir, report))
        return report

    logger.info("Gated pipeline started for %s", source_path)
    rules = load_rules(rules_path)
    data_source = load_json_file(source_path)
    execution = run_file_qa(data_source, rules, logger=logger)
    summary = build_summary(execution, rules)
    qa_report_path = write_report(report_dir, execution, summary)
    notification_path = write_notification_summary(notification_dir, summary, qa_report_path)
    ConsoleNotificationService().notify(summary, qa_report_path)

    report = {
        "file": source_path.name,
        "file_path": str(source_path),
        "file_sha256": file_hash,
        "qa_status": "PASS" if summary["status"] == "PASS" else "FAIL",
        "qa_result_status": summary["status"],
        "qa_pipeline_status": QA_PASS if summary["status"] == "PASS" else QA_FAIL,
        "qa_report": str(qa_report_path),
        "qa_notification": str(notification_path),
        "loader_status": "NOT_STARTED",
        "database_load": "BLOCKED",
        "pipeline_status": LOAD_BLOCKED_BY_QA,
    }

    if summary["status"] != "PASS":
        report["reason"] = "QA validation failed"
        report["pipeline_report"] = str(_write_pipeline_report_next_to_qa(qa_report_path, report))
        _remember_state(state_file, state, file_hash, report)
        logger.info("Database loading blocked because QA status was %s", summary["status"])
        return report

    report["loader_status"] = "STARTED"
    report["pipeline_status"] = LOADER_STARTED
    runner = loader_runner or _run_loader_subprocess
    loader_result = runner(source_path, mode)
    report["loader_returncode"] = loader_result.returncode
    report["loader_stdout"] = loader_result.stdout
    report["loader_stderr"] = loader_result.stderr

    if loader_result.returncode == 0:
        report["loader_status"] = "SUCCESS"
        report["database_load"] = "COMPLETED"
        report["pipeline_status"] = LOADER_SUCCESS
    else:
        report["loader_status"] = "FAILED"
        report["database_load"] = "FAILED"
        report["pipeline_status"] = LOADER_FAILED
        report["reason"] = "Loader/database error"

    report["pipeline_report"] = str(_write_pipeline_report_next_to_qa(qa_report_path, report))
    _remember_state(state_file, state, file_hash, report)
    logger.info("Gated pipeline completed with status: %s", report["pipeline_status"])
    return report


def _run_loader_subprocess(source_path: Path, mode: str) -> LoaderResult:
    completed = subprocess.run(
        [sys.executable, "main.py", "--file", str(source_path), "--mode", mode],
        cwd=LOADER_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    return LoaderResult(completed.returncode, completed.stdout, completed.stderr)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_state(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def _remember_state(path: Path, state: dict, file_hash: str, report: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    state[file_hash] = {
        "file": report["file"],
        "file_path": report["file_path"],
        "qa_status": report["qa_status"],
        "qa_result_status": report.get("qa_result_status", report["qa_status"]),
        "loader_status": report["loader_status"],
        "database_load": report["database_load"],
        "pipeline_status": report["pipeline_status"],
        "pipeline_report": report.get("pipeline_report"),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def _write_pipeline_report_next_to_qa(qa_report_path: Path, report: dict) -> Path:
    path = qa_report_path.parent / "pipeline_report.json"
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return path


def _write_standalone_pipeline_report(report_dir: Path, report: dict) -> Path:
    now = datetime.now(timezone.utc)
    run_dir = _create_report_run_dir(report_dir / now.strftime("%Y-%m-%d"), now.strftime("%Y-%m-%d_%H-%M-%S"))
    path = run_dir / "pipeline_report.json"
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return path


def _create_report_run_dir(report_dir: Path, timestamp: str) -> Path:
    report_dir.mkdir(parents=True, exist_ok=True)
    run_dir = report_dir / timestamp
    suffix = 1
    while run_dir.exists():
        run_dir = report_dir / f"{timestamp}_{suffix}"
        suffix += 1
    run_dir.mkdir(parents=True)
    return run_dir


if __name__ == "__main__":
    raise SystemExit(main())
