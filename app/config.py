"""Настройки приложения. Значения берутся из файла .env в корне проекта."""
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _int(name, default):
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)
DB_PATH = Path(os.getenv("DB_PATH") or DATA_DIR / "app.db")

TG_API_ID = _int("TG_API_ID", 0)
TG_API_HASH = os.getenv("TG_API_HASH", "")
TG_SESSION = str(DATA_DIR / "telegram")
USER_HASH_SALT = os.getenv("USER_HASH_SALT", "tg-trends")

UPDATE_INTERVAL_MIN = _int("UPDATE_INTERVAL_MIN", 30)
HISTORY_DAYS = _int("HISTORY_DAYS", 14)
REFRESH_HOURS = _int("REFRESH_HOURS", 48)
COLLECT_COMMENTS = _int("COLLECT_COMMENTS", 1)

TREND_WINDOW_HOURS = _int("TREND_WINDOW_HOURS", 6)
TREND_BASELINE_WINDOWS = _int("TREND_BASELINE_WINDOWS", 4)
TREND_MIN_MENTIONS = _int("TREND_MIN_MENTIONS", 3)
TREND_GROWTH_PCT = _int("TREND_GROWTH_PCT", 50)
TREND_DROP_PCT = _int("TREND_DROP_PCT", 40)
TREND_PROBABILITY = _int("TREND_PROBABILITY", 60)
TREND_KEYWORDS = _int("TREND_KEYWORDS", 30)
INFLUENCER_MIN_SUBSCRIBERS = _int("INFLUENCER_MIN_SUBSCRIBERS", 0)

LABEL_PER_RUN = _int("LABEL_PER_RUN", 90)
LABEL_MAX = _int("LABEL_MAX", 1500)
LABEL_MIN = _int("LABEL_MIN", 40)
LABEL_BATCH = _int("LABEL_BATCH", 15)

CLUSTERS = _int("CLUSTERS", 8)
CLUSTER_DAYS = _int("CLUSTER_DAYS", 7)

LLM_PROVIDER = os.getenv("LLM_PROVIDER", "none").strip().lower()
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:7b")
OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
LLM_TIMEOUT = _int("LLM_TIMEOUT", 180)

HOST = os.getenv("HOST", "127.0.0.1")
PORT = _int("PORT", 8000)
SECRET_KEY = os.getenv("SECRET_KEY", "change-me")

TZ = ZoneInfo(os.environ["TIMEZONE"]) if os.getenv("TIMEZONE") else datetime.now().astimezone().tzinfo
