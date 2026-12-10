import json
from pathlib import Path


class NotificationService:
    def notify(self, summary: dict, report_path: Path) -> None:
        raise NotImplementedError


class ConsoleNotificationService(NotificationService):
    def notify(self, summary: dict, report_path: Path) -> None:
        print("\nBARKR DATABASE QA")
        print(f"Status: {summary['status']}")
        print(f"Tables scanned: {summary['tables_scanned']}")
        print(f"Records scanned: {summary['records_scanned']}")
        print(f"Checks executed: {summary['checks_executed']}")
        print(f"Passed: {summary['passed']}")
        print(f"Failed: {summary['failed']}")
        print(f"Warnings: {summary['warnings']}")
        print(f"Errors: {summary['errors']}")
        print(f"Critical: {summary['critical']}")
        print(f"Report: {report_path}")


def write_notification_summary(notification_dir: Path, summary: dict, report_path: Path) -> Path:
    date_folder, asset_folder, timestamp = _notification_path_parts(report_path)
    if summary.get("asset_types") or summary.get("asset_type_counts"):
        notification_dir = notification_dir / date_folder / asset_folder
    else:
        notification_dir = notification_dir / date_folder
    notification_dir.mkdir(parents=True, exist_ok=True)
    path = notification_dir / f"notification_{timestamp}.json"
    payload = {
        "title": "BARKR DATABASE QA",
        "status": summary["status"],
        "tables_scanned": summary["tables_scanned"],
        "asset_types": summary.get("asset_types", []),
        "asset_type_counts": summary.get("asset_type_counts", {}),
        "records_scanned": summary["records_scanned"],
        "passed": summary["passed"],
        "failed": summary["failed"],
        "warnings": summary["warnings"],
        "errors": summary["errors"],
        "critical": summary["critical"],
        "report": str(report_path),
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def _notification_path_parts(report_path: Path) -> tuple[str, str, str]:
    timestamp = report_path.parent.name
    asset_folder = "Unknown"
    date_folder = report_path.parent.parent.name
    if report_path.parent.parent.parent.name == "reports":
        return date_folder, asset_folder, timestamp
    asset_folder = report_path.parent.parent.name
    date_folder = report_path.parent.parent.parent.name
    return date_folder, asset_folder, timestamp
