"""Group a completed Database QA run by asset type without rerunning SQL."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.asset_report_groups import group_database_report_files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--stem", help="Combined report stem; inferred if the folder has one QA JSON report.")
    args = parser.parse_args()
    stem = args.stem
    if stem is None:
        reports = list(args.run_dir.glob("*_qa_report.json"))
        if len(reports) != 1:
            parser.error("Expected one QA report JSON in run_dir; supply --stem to select a bundle.")
        stem = reports[0].name.removesuffix("_qa_report.json")
    index = group_database_report_files(args.run_dir, stem)
    for asset in index["assets"]:
        print(f"{asset['report_folder']}: {asset['total_records']} listings, {asset['total_checks']} checks")
    print(f"Total: {index['total_records']} listings, {index['total_checks']} checks")


if __name__ == "__main__":
    main()
