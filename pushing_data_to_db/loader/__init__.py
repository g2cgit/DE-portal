"""Asset-specific PostgreSQL loaders and offline SOT verification."""

from .sot_schema_verifier import verify_sot_json

__all__ = ["verify_sot_json"]
