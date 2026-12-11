"""Env-driven settings. Import `settings` everywhere instead of reading os.environ directly."""
import os
from pathlib import Path

from dotenv import load_dotenv

# Where .env is read from and runs/ is written. Defaults to the directory you start ABP in.
ROOT = Path(os.environ.get("ABP_HOME") or Path.cwd()).resolve()
load_dotenv(ROOT / ".env")

RUNS_DIR = ROOT / "runs"
RUNS_DIR.mkdir(parents=True, exist_ok=True)


class Settings:
    def __getattr__(self, name: str) -> str:  # settings.SHOP_URL etc., re-read each time
        return os.environ.get(name, _DEFAULTS.get(name, ""))


_DEFAULTS = {
    "SHOP_URL": "http://localhost:8001",
    "H_AGENT": "h/web-surfer-flash",
    "H_AGENT_FALLBACK": "h/web-surfer-pro",
    "VLM_BASE_URL": "https://api.hcompany.ai/v1",
    "MINIMISE_WORKERS": "4",
}

settings = Settings()
