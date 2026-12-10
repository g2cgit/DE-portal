import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if __package__ is None or __package__ == "":
    sys.path.insert(0, str(PROJECT_ROOT))

from src.database import connect, load_config
from src.db_pipeline import CHECK_DIR, PipelineOptions, default_pipeline_mode, run_db_qa_pipeline
from src.file_qa_engine import run_file_qa
from src.file_source import load_json_input
from src.input_validator import discover_input_files
from src.logger import setup_logger
from src.notification import ConsoleNotificationService, write_notification_summary
from src.qa_engine import build_summary, run_qa
from src.report_generator import write_report
from src.result_manager import complete_run, create_run, ensure_result_tables, store_results
from src.rule_loader import load_rules


CONFIG_DIR = PROJECT_ROOT / "config"
REPORT_DIR = PROJECT_ROOT / "reports"
LOG_DIR = PROJECT_ROOT / "logs"
NOTIFICATION_DIR = PROJECT_ROOT / "notifications"
INPUT_DIR = PROJECT_ROOT / "input"


def main() -> int:
    load_config(PROJECT_ROOT)
    parser = argparse.ArgumentParser(description="Run the Barkr DB QA pipeline or legacy automated QA validators.")
    parser.add_argument(
        "--mode",
        choices=("seed-and-verify", "verify-only"),
        help="DB QA pipeline mode. Default: seed-and-verify only when APP_ENV=local and ALLOW_LOCAL_SEED=true; otherwise verify-only.",
    )
    parser.add_argument("--source", choices=("input", "database"), help="Legacy QA data source. Use this to run the existing validator engine.")
    parser.add_argument(
        "--qa-source",
        choices=("local", "google-cloud", "check-json"),
        help="QA source: local input, Cloud SQL discovery, or expected JSON files in check/ compared with Cloud SQL.",
    )
    parser.add_argument(
        "--asset-type",
        type=str.lower,
        choices=("artwork", "card", "watch", "jewelry", "jet", "memorabilia", "car", "gpu", "all"),
        help="Asset type for local or Google Cloud post-push QA.",
    )
    parser.add_argument("--input-dir", type=Path, default=INPUT_DIR, help="Folder containing user-provided JSON input files.")
    parser.add_argument("--input-file", type=Path, action="append", help="Use a specific input JSON path. Repeat to select multiple files; default: all files in --input-dir.")
    limits = parser.add_mutually_exclusive_group()
    limits.add_argument("--limit", type=_parse_listing_limit, default=None, metavar="N|all",
                        help="Process the first N matching listings across all files, or all (default).")
    limits.add_argument("--limit-per-source", type=_parse_listing_limit, default=argparse.SUPPRESS, metavar="N|all",
                        help="Input JSON QA: process up to N listings for each source_name across selected files.")
    limits.add_argument("--balanced-sample", action="store_true",
                        help="Database QA: select up to 50 lots per asset type, balanced across auction houses.")
    parser.add_argument("--check-dir", type=Path, default=CHECK_DIR, help="Folder containing expected JSON files for read-only Cloud SQL checks.")
    parser.add_argument("--dry-run", action="store_true", help="Run QA without writing qa_runs or qa_results.")
    parser.add_argument("--table", action="append", help="Run QA for one or more source tables. Repeat it or pass comma-separated names.")
    parser.add_argument("--rule", help="Run one validator, e.g. duplicate_detection or foreign_key_validation.")
    parser.add_argument("--rules", type=Path, default=CONFIG_DIR / "qa_rules.json", help="Path to QA rules JSON.")
    args = parser.parse_args()

    if args.source is None and not args.table and not args.rule:
        qa_source = args.qa_source
        asset_type = args.asset_type
        if not sys.argv[1:]:
            qa_source, asset_type = _prompt_pipeline_selection()
        if qa_source == "exit":
            return 0
        balanced_sample = args.balanced_sample or qa_source == "google-cloud-balanced"
        if qa_source == "google-cloud-balanced":
            qa_source = "google-cloud"
        qa_source = qa_source or "local"
        if balanced_sample and qa_source != "google-cloud":
            parser.error("--balanced-sample is only supported for Database QA (--qa-source google-cloud).")
        if args.input_file and qa_source != "local":
            parser.error("--input-file is only supported for Input JSON QA (--qa-source local).")
        if hasattr(args, "limit_per_source") and qa_source != "local":
            parser.error("--limit-per-source is only supported for Input JSON QA (--qa-source local).")
        input_files = tuple(args.input_file or ())
        if not sys.argv[1:] and qa_source == "local":
            input_files = _prompt_input_files(args.input_dir)
        prompt_source_limits = not sys.argv[1:] and qa_source == "local"
        listing_limit = _prompt_listing_limit() if not sys.argv[1:] and not prompt_source_limits and not balanced_sample else args.limit
        if asset_type == "all":
            selected_asset_types = ("artwork", "card", "watch", "jewelry", "jet", "memorabilia", "car", "gpu")
        else:
            selected_asset_types = () if asset_type is None else (asset_type,)
        pipeline_mode = "verify-only" if qa_source == "google-cloud" else (args.mode or default_pipeline_mode())
        return run_db_qa_pipeline(
            PipelineOptions(
                mode=pipeline_mode,
                input_dir=args.input_dir,
                dry_run=args.dry_run,
                qa_source=qa_source,
                asset_types=selected_asset_types,
                check_dir=args.check_dir,
                listing_limit=listing_limit,
                input_files=input_files,
                select_by_source=prompt_source_limits or hasattr(args, "limit_per_source"),
                per_source_limit=getattr(args, "limit_per_source", None),
                prompt_source_limits=prompt_source_limits,
                balanced_sample=balanced_sample,
            )
        )

    if args.mode or args.limit is not None or args.input_file or hasattr(args, "limit_per_source") or args.balanced_sample:
        print("FAILED: --mode, --limit, --limit-per-source, --balanced-sample and --input-file are for the DB QA pipeline. Do not combine them with legacy --source/--table/--rule options.")
        return 1

    logger = setup_logger(LOG_DIR)
    logger.info("QA run started")

    rules = load_rules(args.rules)
    conn = None
    try:
        table_filter = _parse_table_filter(args.table)
        source = args.source or "input"
        if source == "input":
            data_source = load_json_input(args.input_dir)
            execution = run_file_qa(data_source, rules, table_filter=table_filter, rule_filter=args.rule, logger=logger)
        else:
            config = load_config(PROJECT_ROOT)
            if config.qa_source_mode != "READ_ONLY":
                print("FAILED: QA_SOURCE_MODE must be READ_ONLY for the QA engine.")
                return 1
            conn = connect(config)
            if not args.dry_run:
                with conn:
                    ensure_result_tables(conn)
            execution = run_qa(conn, rules, table_filter=table_filter, rule_filter=args.rule, logger=logger)
        summary = build_summary(execution, rules)

        report_path = write_report(REPORT_DIR, execution, summary)
        notification_path = write_notification_summary(NOTIFICATION_DIR, summary, report_path)

        if args.source == "database" and not args.dry_run:
            with conn:
                create_run(conn, execution.qa_run_id, execution.started_at)
                store_results(conn, execution.issues)
                complete_run(conn, execution.qa_run_id, execution.completed_at, summary)

        ConsoleNotificationService().notify(summary, report_path)
        logger.info("Report generated: %s", report_path)
        logger.info("Notification summary generated: %s", notification_path)
        logger.info("QA run completed with status: %s", summary["status"])
        return 0 if summary["status"] in {"PASS", "WARNING"} else 2
    except Exception as exc:
        logger.exception("QA run failed: %s", exc)
        print(f"FAILED: {exc}")
        return 1
    finally:
        if conn:
            conn.close()


def _parse_table_filter(table_args: list[str] | None) -> set[str] | None:
    if not table_args:
        return None
    tables = set()
    for raw_value in table_args:
        for table_name in raw_value.split(","):
            stripped = table_name.strip()
            if stripped:
                tables.add(stripped)
    return tables or None


def _prompt_pipeline_selection() -> tuple[str, str]:
    print("========================================")
    print("        Automated Database QA")
    print("========================================")
    print("Select QA mode:")
    print("1. Input JSON QA")
    print("2. Check JSON -> Cloud Database QA")
    print("3. Database QA")
    print("4. Exit")
    print("5. Database QA - 50 lots per asset type (balanced by auction house)")
    mode_choice = _prompt_number("Enter your choice: ", {1, 2, 3, 4, 5})
    if mode_choice == 4:
        return "exit", ""

    source = {1: "local", 2: "check-json", 3: "google-cloud", 5: "google-cloud-balanced"}[mode_choice]
    print()
    print("Select Asset Type:")
    assets = {
        1: "artwork", 2: "card", 3: "watch", 4: "jewelry", 5: "jet",
        6: "memorabilia", 7: "car", 8: "gpu", 9: "all",
    }
    for number, asset in assets.items():
        print(f"{number}. {asset.title() if asset != 'all' else 'All'}")
    asset_choice = _prompt_number("Enter your choice: ", set(assets))
    return source, assets[asset_choice]


def _prompt_input_files(input_dir: Path) -> tuple[Path, ...]:
    files = discover_input_files(input_dir)
    print()
    print(f"Select input JSON file from {input_dir}:")
    if not files:
        print("No input JSON files found.")
        return ()
    for number, path in enumerate(files, 1):
        print(f"{number}. {path.name}")
    all_choice = len(files) + 1
    print(f"{all_choice}. All input files")
    choice = _prompt_number("Enter your choice: ", set(range(1, all_choice + 1)))
    return () if choice == all_choice else (files[choice - 1],)


def _parse_listing_limit(value: str) -> int | None:
    text = value.strip().lower()
    if text == "all":
        return None
    try:
        count = int(text)
    except ValueError:
        count = 0
    if count <= 0:
        raise argparse.ArgumentTypeError("Enter a positive listing count (e.g. 50) or 'all'.")
    return count


def _prompt_listing_limit() -> int | None:
    print()
    print("How many listings do you want to process?")
    while True:
        try:
            answer = input("Enter a number (e.g. 50) or 'all' [all]: ").strip()
        except EOFError:
            raise SystemExit("No listing count supplied; run cancelled.")
        try:
            return _parse_listing_limit(answer or "all")
        except argparse.ArgumentTypeError as exc:
            print(exc)


def _prompt_number(prompt: str, allowed: set[int]) -> int:
    while True:
        try:
            value = int(input(prompt).strip())
        except (EOFError, ValueError):
            value = -1
        if value in allowed:
            return value
        print(f"Enter one of: {', '.join(str(item) for item in sorted(allowed))}")


if __name__ == "__main__":
    raise SystemExit(main())
