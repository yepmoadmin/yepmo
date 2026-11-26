"""Environment-based configuration and policy loading. No secrets in code."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """Minimal .env reader (no dependency). Existing environment variables win."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


_load_dotenv(ROOT / ".env")


def _path(env: str, default: str) -> Path:
    p = Path(os.environ.get(env, default))
    return p if p.is_absolute() else ROOT / p


@dataclass
class Settings:
    mode: str = field(default_factory=lambda: os.environ.get("SCOUT_MODE", "research"))
    db_path: Path = field(default_factory=lambda: _path("SCOUT_DB_PATH", "./data/scout.db"))
    risk_policy_path: Path = field(default_factory=lambda: _path("SCOUT_RISK_POLICY", "./config/risk_policy.toml"))
    profile_path: Path = field(default_factory=lambda: _path("SCOUT_PROFILE", "./config/profile.toml"))
    csv_dir: Path = field(default_factory=lambda: _path("SCOUT_CSV_DIR", "./data/market"))
    allow_simulated: bool = field(default_factory=lambda: os.environ.get("SCOUT_ALLOW_SIMULATED", "false").lower() == "true")
    stooq_enabled: bool = field(default_factory=lambda: os.environ.get("STOOQ_ENABLED", "false").lower() == "true")
    timezone: str = field(default_factory=lambda: os.environ.get("SCOUT_TIMEZONE", "Europe/London"))
    llm_model: str = field(default_factory=lambda: os.environ.get("SCOUT_LLM_MODEL", "claude-opus-5-5"))

    def __post_init__(self):
        if self.mode != "research":
            # Real-money execution is not implemented. Refuse rather than pretend.
            raise RuntimeError("Only SCOUT_MODE=research is supported. Real-money trading is not built.")

    @staticmethod
    def has_secret(name: str) -> bool:
        """Report whether a key is configured without ever returning its value."""
        return bool(os.environ.get(name, "").strip())


def load_toml(path: Path) -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)
