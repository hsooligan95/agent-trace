"""User configuration for AgentTrace — the setup wizard's memory.

`agenttrace setup` asks plain questions once and saves the answers
here; afterwards the everyday commands (`verify`, `anchor`, `query`,
the dashboard) use the saved store/anchor paths when the user does
not pass flags. Nothing in this file is secret: the signing key
lives in its own file (signing-key, mode 600) in the same home.

Home resolution: $AGENTTRACE_HOME, else ~/.agenttrace.
Config file: <home>/config.json — {"store": ..., "anchors": ...,
"environment": ...}, every field optional.
"""

from __future__ import annotations

import json
import os
from pathlib import Path


def home() -> Path:
    return Path(os.environ.get("AGENTTRACE_HOME") or Path.home() / ".agenttrace")


def config_path() -> Path:
    return home() / "config.json"


def key_path() -> Path:
    return home() / "signing-key"


def ed25519_key_path() -> Path:
    return home() / "signing-key-ed25519.pem"


def load_config() -> dict:
    path = config_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def save_config(config: dict) -> Path:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    return path


def default_store() -> str | None:
    return load_config().get("store") or None


def default_anchors() -> str | None:
    return load_config().get("anchors") or None
