"""
ArbScope - Centralized Configuration
All paths and constants used across the application.
"""
import os
from pathlib import Path

# Project root is the parent of the arbscope package directory
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# ── Data Paths ──────────────────────────────────────────
DATA_DIR = str(PROJECT_ROOT / "data")
DB_PATH = str(PROJECT_ROOT / "data" / "arbscope.db")
MARKETS_DIR = str(PROJECT_ROOT / "data" / "markets")
LOGS_DIR = str(PROJECT_ROOT / "logs")
PENDING_PATH = str(PROJECT_ROOT / "data" / "markets" / "new_markets_pending.json")

# ── Redis ───────────────────────────────────────────────
REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379")
REDIS_ORDERBOOK_TTL = int(os.environ.get("REDIS_OB_TTL", "600"))

# ── API Keys ────────────────────────────────────────────
OPINION_API_KEY = os.environ.get("OPINION_API_KEY", "")

# ── Scheduler Intervals ────────────────────────────────
INTERVAL_REFRESH_OUTCOMES = int(os.environ.get("INTERVAL_REFRESH", "60"))       # seconds
INTERVAL_FULL_MARKET = int(os.environ.get("INTERVAL_FULL", str(8 * 3600)))      # seconds

# ── Ensure runtime directories exist ───────────────────
for _d in [DATA_DIR, MARKETS_DIR, LOGS_DIR]:
    os.makedirs(_d, exist_ok=True)
