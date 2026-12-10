"""Local compatibility module for the supplied SOT confirmation script."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sot_checker.checker import verify_sot_json

__all__ = ["verify_sot_json"]
