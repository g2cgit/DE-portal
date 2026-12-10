import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class DbConfig:
    host: str
    port: int
    dbname: str
    user: str
    password: str
    qa_source_mode: str


def load_config(project_root: Path) -> DbConfig:
    # Every pipeline stage reads the workspace-root file, independent of cwd.
    _load_env_file(Path(project_root).resolve().parent / ".env")
    return DbConfig(
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "5432")),
        dbname=os.getenv("DB_NAME", "barkr"),
        user=os.getenv("DB_USER", "postgres"),
        password=os.getenv("DB_PASSWORD", ""),
        qa_source_mode=os.getenv("QA_SOURCE_MODE", "READ_ONLY").upper(),
    )


def connect(config: DbConfig):
    import psycopg2

    return psycopg2.connect(
        host=config.host,
        port=config.port,
        dbname=config.dbname,
        user=config.user,
        password=config.password,
    )


def _load_env_file(path: Path) -> None:
    if not path.exists():
        return
    try:
        from dotenv import load_dotenv

        load_dotenv(path, override=os.getenv("BARKR_ENV_OVERRIDE") == "1", interpolate=False)
        return
    except ModuleNotFoundError:
        pass

    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        if os.getenv("BARKR_ENV_OVERRIDE") == "1":
            os.environ[key.strip()] = value.strip().strip('"').strip("'")
        else:
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
