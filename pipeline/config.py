"""Env-driven settings. Import `settings` everywhere instead of reading os.environ directly."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

RUNS_DIR = ROOT / "runs"
RUNS_DIR.mkdir(exist_ok=True)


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
