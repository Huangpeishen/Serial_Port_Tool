from __future__ import annotations

import os
from pathlib import Path


def data_dir() -> Path:
    env = os.environ.get("SERIALBENCH_HOME")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".serialbench"


def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def logs_dir() -> Path:
    return ensure_dir(data_dir() / "logs")


def captures_dir() -> Path:
    return ensure_dir(data_dir() / "captures")


def db_path() -> Path:
    return data_dir() / "serialbench.db"


def config_path() -> Path:
    return data_dir() / "config.toml"


def diagnostics_dir() -> Path:
    return ensure_dir(data_dir() / "diagnostics")
