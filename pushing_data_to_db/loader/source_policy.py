"""Asset-specific source approvals and non-blocking historical-name notices."""
from __future__ import annotations

import json
import re
from pathlib import Path

POLICY_PATH = Path(__file__).resolve().parents[2] / "sot_checker" / "SOT_Guidelines" / "source_name_policy.json"


def name_key(value):
    # Accept display names and existing identifiers (Christies, Aircraft_Bluebook).
    return re.sub(r"[\s_'\u2018\u2019-]+", "", value.casefold()) if isinstance(value, str) else None


def load_source_policy():
    policy = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
    if not isinstance(policy, dict):
        raise ValueError("Source policy must be a JSON object.")
    sources, aliases = policy.get("approved_sources"), policy.get("legacy_aliases")
    if not isinstance(sources, dict) or not isinstance(aliases, dict):
        raise ValueError("Source policy must define approved_sources and legacy_aliases objects.")
    for asset, names in sources.items():
        if not isinstance(asset, str) or not isinstance(names, list) or not names or any(not isinstance(n, str) or not n.strip() for n in names):
            raise ValueError("Each source policy asset must have a non-empty list of source names.")
        if len({name_key(n) for n in names}) != len(names):
            raise ValueError(f"Duplicate source names in policy for {asset}.")
    if any(not isinstance(k, str) or not isinstance(v, str) or not k.strip() or not v.strip() for k, v in aliases.items()):
        raise ValueError("Source aliases must map non-empty names to approved current names.")
    return policy


def source_decision(policy, asset, value):
    """None means retain this asset's CSV rule; otherwise return an approval decision."""
    names = policy["approved_sources"].get(str(asset).casefold())
    if names is None:
        return None
    approved = {name_key(n): n for n in names}
    key = name_key(value)
    if key in approved:
        return {"allowed": True, "legacy": False, "current_name": approved[key], "allowed_values": names}
    aliases = {name_key(k): name_key(v) for k, v in policy["legacy_aliases"].items()}
    current = aliases.get(key)
    if current in approved:
        return {"allowed": True, "legacy": True, "current_name": approved[current], "allowed_values": names}
    return {"allowed": False, "legacy": False, "current_name": None, "allowed_values": names}


def allowed_source_values(policy, asset):
    names = policy["approved_sources"].get(str(asset).casefold())
    if names is None:
        return None
    approved = {name_key(n) for n in names}
    return names + [alias for alias, current in policy["legacy_aliases"].items() if name_key(current) in approved]
