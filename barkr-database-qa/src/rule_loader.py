import json
from pathlib import Path
from typing import Any


def load_rules(path: Path) -> dict[str, Any]:
    rules = json.loads(path.read_text(encoding="utf-8"))
    sot_feature_rules_dir = path.parent / "sot_feature_rules"
    if sot_feature_rules_dir.exists():
        rules["sot_feature_rules"] = {}
        for sot_rules_path in sorted(sot_feature_rules_dir.glob("*.json")):
            if sot_rules_path.stem == "index":
                continue
            sot_rules = json.loads(sot_rules_path.read_text(encoding="utf-8"))
            asset_type = sot_rules.get("asset_type") or sot_rules_path.stem
            rules["sot_feature_rules"][asset_type] = sot_rules
    return rules


def is_enabled(rules: dict[str, Any], rule_name: str) -> bool:
    return bool(rules.get("global_rules", {}).get(rule_name, False))


def severity(rules: dict[str, Any], key: str, default: str = "ERROR") -> str:
    return rules.get("severities", {}).get(key, default)
