"""Verify shared configuration without connecting to PostgreSQL."""
import importlib
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "barkr-database-qa"))


@pytest.mark.parametrize("asset", ["artwork", "car", "card", "gpu", "jet", "jewelry", "memorabilia", "watch"])
def test_qa_and_each_loader_read_root_env_from_another_directory(tmp_path, monkeypatch, asset):
    from src.database import load_config

    monkeypatch.setattr(os, "environ", os.environ.copy())
    for key in ("DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD", "QA_SOURCE_MODE"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / ".env").write_text(
        'DB_HOST=shared-host\nDB_PORT=5544\nDB_NAME=shared-db\nDB_USER=shared-user\n'
        'DB_PASSWORD="test-password-with-#-and-=characters"\nQA_SOURCE_MODE=READ_ONLY\n', encoding="utf-8")
    engine = tmp_path / "barkr-database-qa"
    loader_dir = tmp_path / "pushing_data_to_db/loader"
    engine.mkdir()
    loader_dir.mkdir(parents=True)
    # Old nested files must not override the one shared configuration.
    (engine / ".env").write_text("DB_HOST=wrong-qa-host\n")
    (loader_dir.parent / ".env").write_text("DB_HOST=wrong-loader-host\n")
    monkeypatch.chdir(tmp_path.parent)
    config = load_config(engine)
    expected = dict(host=config.host, port=str(config.port), dbname=config.dbname, user=config.user, password=config.password)
    assert expected == dict(host="shared-host", port="5544", dbname="shared-db", user="shared-user",
                            password="test-password-with-#-and-=characters")
    # Test the standalone loader with a fresh environment, not inherited QA values.
    for key in ("DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD"):
        monkeypatch.delenv(key)
    module = importlib.import_module(f"pushing_data_to_db.loader.barkr_{asset}_db_loader")
    monkeypatch.setattr(module, "__file__", str(loader_dir / f"barkr_{asset}_db_loader.py"))
    calls = []
    monkeypatch.setattr(module.psycopg2, "connect", lambda **kwargs: calls.append(kwargs) or object())
    module.connect_db()
    assert calls == [expected]


def test_explicit_environment_overrides_root_env(tmp_path, monkeypatch):
    from src.database import load_config

    monkeypatch.setattr(os, "environ", os.environ.copy())
    (tmp_path / ".env").write_text("DB_HOST=root-host\n")
    monkeypatch.setenv("DB_HOST", "explicit-host")
    assert load_config(tmp_path / "barkr-database-qa").host == "explicit-host"
