import os
from pathlib import Path
from typing import List

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
TEMP_DIR = BASE_DIR / "temp"

DATA_DIR.mkdir(parents=True, exist_ok=True)
TEMP_DIR.mkdir(parents=True, exist_ok=True)

STATE_FILE = DATA_DIR / "bot_state.json"

BOT_TOKEN: str = os.getenv("BOT_TOKEN", "").strip()
OWNER_ID: int = int(os.getenv("OWNER_ID", "8283878643").strip() or "8283878643")
OWNER_USERNAME: str = os.getenv("OWNER_USERNAME", "@isurajsethh").strip() or "@isurajsethh"
if not OWNER_USERNAME.startswith("@"):
    OWNER_USERNAME = f"@{OWNER_USERNAME}"
OWNER_CLEAN: str = OWNER_USERNAME.lstrip("@")

BRAND_NAME: str = "Mr.Sanskari"
STORAGE_CHANNEL_ID: int = int(os.getenv("STORAGE_CHANNEL_ID", "0").strip() or "0")
PORT: int = int(os.getenv("PORT", "10000").strip() or "10000")

_raw_force = os.getenv("FORCE_JOIN_CHATS", "").strip()
DEFAULT_FORCE_JOIN: List[str] = [
    item.strip() for item in _raw_force.split(",") if item.strip()
]

DEFAULT_PLANS = {
    "standard": {
        "key": "standard",
        "title": "Standard Plan",
        "duration_label": "1 day",
        "duration_seconds": 86400,
        "reminder_seconds": 7200,
        "price_label": "₹29",
        "description": "Core quizzes, .txt/.md/.json play, and standard reports.",
        "is_custom_days": False,
    },
    "premium": {
        "key": "premium",
        "title": "Premium Plan",
        "duration_label": "7 days",
        "duration_seconds": 7 * 86400,
        "reminder_seconds": 172800,
        "price_label": "₹99",
        "description": "Full quiz builder, HTML interactive tests, PDF series, and storage save.",
        "is_custom_days": False,
    },
    "max": {
        "key": "max",
        "title": "Max Plan",
        "duration_label": "30 days",
        "duration_seconds": 30 * 86400,
        "reminder_seconds": 172800,
        "price_label": "₹199",
        "description": "All quiz modes, custom PDF styling, batch and filter controls.",
        "is_custom_days": False,
    },
    "ultimate": {
        "key": "ultimate",
        "title": "Ultimate Plan",
        "duration_label": "Custom Days",
        "duration_seconds": 3 * 86400,
        "reminder_seconds": 172800,
        "price_label": "Custom",
        "description": "Choose your own days -> Send to Admin -> Custom Redeem Code.",
        "is_custom_days": True,
    },
}
