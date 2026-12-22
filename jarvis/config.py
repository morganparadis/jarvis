"""Settings from config.toml, secrets from .env."""
import os
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"


def merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for key, value in over.items():
        both = isinstance(value, dict) and isinstance(out.get(key), dict)
        out[key] = merge(out[key], value) if both else value
    return out


def load() -> dict:
    config = tomllib.loads((ROOT / "config.example.toml").read_text("utf-8"))
    mine = ROOT / "config.toml"
    if mine.exists():
        config = merge(config, tomllib.loads(mine.read_text("utf-8-sig")))
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text("utf-8-sig").splitlines():
            key, sep, value = line.partition("=")
            if sep and value.strip() and not key.strip().startswith("#"):
                os.environ.setdefault(key.strip(), value.strip().strip("\"'"))
    DATA.mkdir(exist_ok=True)
    return config
