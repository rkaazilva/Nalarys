import os
from pathlib import Path
from dotenv import load_dotenv

# Base Paths
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
RAW_DATA_DIR = DATA_DIR / "raw"
PROCESSED_DATA_DIR = DATA_DIR / "processed"
SAMPLE_DATA_DIR = DATA_DIR / "sample"

# Load environment variables from .env if present
load_dotenv(BASE_DIR / ".env")
if BASE_DIR.name == "app" and (BASE_DIR.parent / ".env").is_file():
    load_dotenv(BASE_DIR.parent / ".env", override=False)

# Database Backend ("sqlite" skips PostgreSQL probe)
DB_BACKEND = os.getenv("DB_BACKEND", "").strip().lower()

# PostgreSQL Database Configuration
# Uses psycopg2 driver (postgresql+psycopg2://)
DEFAULT_POSTGRES_URL = "postgresql+psycopg2://postgres:postgres@localhost:5432/saingan_nolimit"
raw_db_url = os.getenv("DATABASE_URL", DEFAULT_POSTGRES_URL)

if raw_db_url.startswith("postgresql://"):
    DATABASE_URL = raw_db_url.replace("postgresql://", "postgresql+psycopg2://", 1)
else:
    DATABASE_URL = raw_db_url

# Fallback local SQLite path
SQLITE_FALLBACK_URL = f"sqlite:///{BASE_DIR / 'social_intelligence.db'}"

# Proxy & Session Pool Settings (optional)
PROXY_URL = os.getenv("PROXY_URL", "").strip()
PROXY_URLS = os.getenv("PROXY_URLS", "").strip()
_raw_pool_dir = os.getenv("SESSION_POOL_DIR", "").strip()
if _raw_pool_dir:
    _pool_p = Path(_raw_pool_dir)
    SESSION_POOL_DIR = _pool_p if _pool_p.is_absolute() else (BASE_DIR / _pool_p)
else:
    SESSION_POOL_DIR = BASE_DIR / "config" / "cookies" / "pool"

# Public Web Campaign, Queue & Cache Settings
PUBLIC_WHATSAPP_NUMBER = os.getenv("PUBLIC_WHATSAPP_NUMBER", "").strip()
PUBLIC_CACHE_TTL_HOURS = int(os.getenv("PUBLIC_CACHE_TTL_HOURS", "24"))
PUBLIC_SCAN_WORKERS = max(1, int(os.getenv("PUBLIC_SCAN_WORKERS", "4")))
PUBLIC_SCAN_QUEUE_MAXSIZE = max(1, int(os.getenv("PUBLIC_SCAN_QUEUE_MAXSIZE", "120")))
PUBLIC_SCAN_JOB_TIMEOUT_SEC = max(1.0, float(os.getenv("PUBLIC_SCAN_JOB_TIMEOUT_SEC", "120")))
PUBLIC_RATE_LIMIT_MAX_SCANS = max(1, int(os.getenv("PUBLIC_RATE_LIMIT_MAX_SCANS", "8")))

# UI Background Auto-Scheduler
SCHEDULER_POLL_SECONDS = max(5, int(os.getenv("SCHEDULER_POLL_SECONDS", "30")))

# Optional Outbound Alerts (Webhook / Telegram for Viral & Crisis Notifications)
ALERT_WEBHOOK_URL = os.getenv("ALERT_WEBHOOK_URL", "").strip()
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()

# Optional LLM Context for Sentiment / Sarcasm Classification
SENTIMENT_LLM_ENABLED = os.getenv("SENTIMENT_LLM_ENABLED", "").strip().lower()
SENTIMENT_LLM_PROVIDER = os.getenv("SENTIMENT_LLM_PROVIDER", "").strip().lower()
SENTIMENT_LLM_API_KEY = os.getenv("SENTIMENT_LLM_API_KEY", "").strip()
SENTIMENT_LLM_BASE_URL = os.getenv("SENTIMENT_LLM_BASE_URL", "").strip()
SENTIMENT_LLM_MODEL = os.getenv("SENTIMENT_LLM_MODEL", "").strip()
SENTIMENT_LLM_TIMEOUT_SEC = max(1.0, float(os.getenv("SENTIMENT_LLM_TIMEOUT_SEC", "12.0")))

# Ensure data directories exist
for directory in [DATA_DIR, RAW_DATA_DIR, PROCESSED_DATA_DIR, SAMPLE_DATA_DIR]:
    directory.mkdir(parents=True, exist_ok=True)

# Prescriptive Thresholds
THRESHOLDS = {
    "high_buying_intent_rate": 0.20,      # If >20% comments ask about purchase -> high conversion opportunity
    "price_resistance_rate": 0.15,        # If >15% comments complain price -> resistance warning
    "competitor_friction_rate": 0.25,     # If >25% competitor comments cite quality/shipping issues -> exploit gap
    "unmet_demand_mention_min": 3,        # Min mentions of missing size/color to trigger inventory prescription
    "deadstock_velocity_drop": -0.30      # 30% drop in engagement / interest over period
}
