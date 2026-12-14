import asyncio
import copy
import datetime
import json
import random
import string
import time
from typing import Any, Dict, Optional

from config import (
    BRAND_NAME,
    DEFAULT_FORCE_JOIN,
    DEFAULT_PLANS,
    OWNER_ID,
    OWNER_USERNAME,
    STATE_FILE,
    STORAGE_CHANNEL_ID,
)

_STATE_LOCK = asyncio.Lock()

ALL_ADMIN_RIGHTS = [
    "quiz_create",
    "quiz_run",
    "quiz_manage",
    "html_pdf",
    "batch_filter",
    "redeem_view",
]


def _default_state() -> Dict[str, Any]:
    now = int(time.time())
    return {
        "brand": BRAND_NAME,
        "owner_id": OWNER_ID,
        "owner_username": OWNER_USERNAME,
        "storage_channel_id": STORAGE_CHANNEL_ID,
        "force_join_chats": list(DEFAULT_FORCE_JOIN),
        "force_join_mode": "all",
        "permission_mode": "owner_admin",
        "admin_rights_mode": "all",
        "maintenance_mode": False,
        "sleep_mode": False,
        "promo_message": f"Powered by {BRAND_NAME} | Contact {OWNER_USERNAME}",
        "default_watermark": BRAND_NAME,
        "default_logo_path": "",
        "admins": {},
        "known_users": {},
        "user_plans": {},
        "plans": copy.deepcopy(DEFAULT_PLANS),
        "redeem_codes": {},
        "plan_requests": [],
        "banned_users": {},
        "quizzes": {},
        "batches": {},
        "filters": [],
        "auto_delete_words": [],
        "quiz_counter": 1000,
        "created_at": now,
    }


def _sanitize_brand_strings(obj: Any) -> Any:
    if isinstance(obj, str):
        return obj
    if isinstance(obj, list):
        return [_sanitize_brand_strings(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _sanitize_brand_strings(v) for k, v in obj.items()}
    return obj


def load_state_sync() -> Dict[str, Any]:
    state = _default_state()
    if STATE_FILE.exists():
        try:
            raw = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k, v in raw.items():
                    if k == "plans" and isinstance(v, dict):
                        merged_plans = copy.deepcopy(DEFAULT_PLANS)
                        merged_plans.update(v)
                        state["plans"] = merged_plans
                    else:
                        state[k] = v
        except Exception:
            pass
    state = _sanitize_brand_strings(state)
    state["brand"] = BRAND_NAME
    state["owner_id"] = OWNER_ID
    state["owner_username"] = OWNER_USERNAME
    if not state.get("storage_channel_id") and STORAGE_CHANNEL_ID:
        state["storage_channel_id"] = STORAGE_CHANNEL_ID
    return state


def save_state_sync(state: Dict[str, Any]) -> None:
    clean = _sanitize_brand_strings(state)
    clean["brand"] = BRAND_NAME
    tmp_path = STATE_FILE.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(STATE_FILE)


async def mutate_state(mutator) -> Any:
    async with _STATE_LOCK:
        state = load_state_sync()
        result = mutator(state)
        save_state_sync(state)
        return result


async def read_state() -> Dict[str, Any]:
    async with _STATE_LOCK:
        return load_state_sync()


def is_owner(user_id: int) -> bool:
    return int(user_id) == int(OWNER_ID)


def is_admin(state: Dict[str, Any], user_id: int) -> bool:
    if is_owner(user_id):
        return True
    return str(user_id) in state.get("admins", {})


def has_admin_right(state: Dict[str, Any], user_id: int, right: str) -> bool:
    if is_owner(user_id):
        return True
    adm = state.get("admins", {}).get(str(user_id))
    if not adm:
        return False
    rights = adm.get("rights", ALL_ADMIN_RIGHTS)
    return "all" in rights or right in rights


def generate_plan_user_id(plan_key: str, user_id: int) -> str:
    prefix_map = {
        "standard": "MR-STD",
        "premium": "MR-PRM",
        "max": "MR-MAX",
        "ultimate": "MR-ULT",
    }
    prefix = prefix_map.get(plan_key.lower(), "MR-PLN")
    suffix = "".join(random.choices(string.ascii_uppercase + string.digits, k=4))
    return f"{prefix}-{user_id}-{suffix}"


def generate_quiz_id(state: Dict[str, Any]) -> str:
    state["quiz_counter"] = int(state.get("quiz_counter", 1000)) + 1
    num = state["quiz_counter"]
    code = "".join(random.choices(string.ascii_uppercase + string.digits, k=3))
    return f"MRQ-{num}-{code}"


def get_active_plan(state: Dict[str, Any], user_id: int) -> Optional[Dict[str, Any]]:
    now = int(time.time())
    rec = state.get("user_plans", {}).get(str(user_id))
    if not rec:
        return None
    if int(rec.get("expires_at", 0)) <= now:
        return None
    return rec


def has_bot_access(state: Dict[str, Any], user_id: int) -> bool:
    if str(user_id) in state.get("banned_users", {}):
        return False
    if is_owner(user_id) or is_admin(state, user_id):
        return True
    return get_active_plan(state, user_id) is not None


def format_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    if seconds >= 86400 and seconds % 86400 == 0:
        days = seconds // 86400
        return f"{days} दिन"
    if seconds >= 3600 and seconds % 3600 == 0:
        hrs = seconds // 3600
        return f"{hrs} घंटे"
    if seconds >= 60:
        mins = seconds // 60
        return f"{mins} मिनट"
    return f"{seconds} सेकंड"


def format_timestamp(ts: int) -> str:
    if not ts:
        return "N/A"
    dt = datetime.datetime.fromtimestamp(int(ts))
    return dt.strftime("%d-%m-%Y %H:%M")


def resolve_user_by_any_id(state: Dict[str, Any], query_id: str) -> Optional[Dict[str, Any]]:
    q = str(query_id).strip()
    if not q:
        return None
    q_upper = q.upper()

    for uid_str, b in state.get("banned_users", {}).items():
        if uid_str == q or str(b.get("generated_id", "")).upper() == q_upper:
            k = state.get("known_users", {}).get(uid_str, {})
            up = state.get("user_plans", {}).get(uid_str, {})
            return {
                "user_id": int(uid_str),
                "generated_id": b.get("generated_id") or up.get("generated_id") or f"MR-USR-{uid_str}",
                "name": b.get("name") or k.get("name") or "Unknown User",
                "username": b.get("username") or k.get("username") or "None",
                "is_banned": True,
                "plan": up,
            }

    for uid_str, up in state.get("user_plans", {}).items():
        if uid_str == q or str(up.get("generated_id", "")).upper() == q_upper:
            k = state.get("known_users", {}).get(uid_str, {})
            return {
                "user_id": int(uid_str),
                "generated_id": up.get("generated_id") or f"MR-PLN-{uid_str}",
                "name": k.get("name") or "Unknown User",
                "username": k.get("username") or "None",
                "is_banned": False,
                "plan": up,
            }

    if q in state.get("known_users", {}):
        k = state["known_users"][q]
        up = state.get("user_plans", {}).get(q, {})
        return {
            "user_id": int(q),
            "generated_id": up.get("generated_id") or f"MR-USR-{q}",
            "name": k.get("name") or "Unknown User",
            "username": k.get("username") or "None",
            "is_banned": False,
            "plan": up,
        }

    return None
