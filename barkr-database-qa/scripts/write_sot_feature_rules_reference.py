import json
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = PROJECT_ROOT / "config"
SOT_RULES_DIR = CONFIG_DIR / "sot_feature_rules"
OUTPUT_PATH = CONFIG_DIR / "SOT_FEATURE_RULES_REFERENCE.md"


def main() -> int:
    index_path = SOT_RULES_DIR / "index.json"
    index_data = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {}
    lines = [
        "# SOT Feature Rules Reference",
        "",
        "Source folder: `config/sot_feature_rules`",
        "Source workbooks: `" + "`, `".join(index_data.get("source_workbooks") or [index_data.get("source_workbook", "unknown")]) + "`",
        "",
        "This document summarizes the feature-level QA rules generated from the SOT workbook.",
        "",
    ]
    for path in sorted(SOT_RULES_DIR.glob("*.json")):
        if path.name == "index.json":
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        lines.extend(
            [
                f"## {data.get('asset_type', path.stem)}",
                "",
                f"Feature count: {data.get('feature_count', 0)}",
                "",
                "| Feature | Data Type | Definition | Sample | Rules | Severity |",
                "|---|---|---|---|---|---|",
            ]
        )
        for feature, config in data.get("features", {}).items():
            rules = ", ".join(config.get("rules", []))
            lines.append(
                "| `{feature}` | {data_type} | {definition} | {sample} | {rules} | {severity} |".format(
                    feature=escape_markdown(feature),
                    data_type=escape_markdown(config.get("data_type")),
                    definition=escape_markdown(config.get("definition")),
                    sample=escape_markdown(config.get("sample")),
                    rules=escape_markdown(rules),
                    severity=escape_markdown(config.get("severity")),
                )
            )
        lines.append("")
    OUTPUT_PATH.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {OUTPUT_PATH}")
    return 0


def escape_markdown(value) -> str:
    if value is None:
        return ""
    return str(value).replace("\n", " ").replace("|", "\\|")


if __name__ == "__main__":
    raise SystemExit(main())
