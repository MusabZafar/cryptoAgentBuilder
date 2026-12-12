"""Environment-backed runtime settings for the crypto project."""
from __future__ import annotations

import os
import importlib.util
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

CRYPTO_DIR = Path(__file__).resolve().parent.parent
ROOT_DIR = CRYPTO_DIR.parent

DEFAULT_AGENTROUTER_HEADERS: dict[str, str] = {
    "User-Agent": "claude-cli/1.0.0 (external, cli)",
    "x-app": "cli",
    "anthropic-beta": "claude-code-20250219",
}


@dataclass(frozen=True)
class Settings:
    agentrouter_api_key: str | None
    agentrouter_base_url: str
    agentrouter_model: str
    agentrouter_headers: dict[str, str] = field(
        default_factory=lambda: dict(DEFAULT_AGENTROUTER_HEADERS)
    )
    serper_api_key: str | None = None
    coingecko_api_key: str | None = None
    crewai_tracing_enabled: bool = False
    host: str = "127.0.0.1"
    port: int = 8000
    report_file: Path = CRYPTO_DIR / "crypto-report.md"
    static_dir: Path = CRYPTO_DIR / "static"
    job_db: Path = CRYPTO_DIR / "data" / "jobs.sqlite3"
    api_token: str | None = None

    def missing_analysis_keys(self) -> list[str]:
        missing: list[str] = []
        if not self.agentrouter_api_key:
            missing.append("AGENTROUTER_API_KEY")
        if not self.serper_api_key:
            missing.append("SERPER_API_KEY")
        return missing

    def missing_analysis_runtime(self) -> list[str]:
        return [name for name in ("crewai", "crewai_tools") if importlib.util.find_spec(name) is None]


def load_settings() -> Settings:
    local_env = CRYPTO_DIR / ".env"
    env_file = local_env if local_env.exists() else ROOT_DIR / ".env"
    load_dotenv(dotenv_path=env_file, override=False)

    for key, val in list(os.environ.items()):
        if val == "" and key.isupper():
            os.environ.pop(key, None)

    tracing_raw = os.getenv("CREWAI_TRACING_ENABLED", "false").strip().lower()
    tracing_enabled = tracing_raw in ("1", "true", "yes")
    os.environ.setdefault("CREWAI_TRACING_ENABLED", "true" if tracing_enabled else "false")

    try:
        port = int(os.getenv("PORT", "8000"))
    except ValueError:
        port = 8000

    host = os.getenv("HOST", "127.0.0.1")
    if host not in ("127.0.0.1", "localhost", "::1") and not os.getenv("CRYPTO_API_TOKEN"):
        raise ValueError("CRYPTO_API_TOKEN is required when binding outside localhost")

    return Settings(
        agentrouter_api_key=os.getenv("AGENTROUTER_API_KEY"),
        agentrouter_base_url=os.getenv("AGENTROUTER_BASE_URL", "https://agentrouter.org"),
        agentrouter_model=os.getenv("AGENTROUTER_MODEL", "gpt-6.2-sol"),
        serper_api_key=os.getenv("SERPER_API_KEY"),
        coingecko_api_key=os.getenv("COINGECKO_API_KEY"),
        crewai_tracing_enabled=tracing_enabled,
        host=host,
        port=port,
        job_db=Path(os.getenv("CRYPTO_JOB_DB", str(CRYPTO_DIR / "data" / "jobs.sqlite3"))),
        api_token=os.getenv("CRYPTO_API_TOKEN"),
    )
