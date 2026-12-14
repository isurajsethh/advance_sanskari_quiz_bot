import asyncio
import collections
import datetime
import logging
import os
import shutil
import time
from typing import Deque, Dict, List

from aiohttp import web
from config import BRAND_NAME, OWNER_USERNAME, PORT, TEMP_DIR


class LiveLogHandler(logging.Handler):
    def __init__(self, maxlen: int = 400) -> None:
        super().__init__()
        self.buffer: Deque[str] = collections.deque(maxlen=maxlen)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            self.buffer.append(msg)
        except Exception:
            pass

    def get_recent(self, limit: int = 35) -> List[str]:
        items = list(self.buffer)
        return items[-max(1, min(limit, len(items))):] if items else [f"[{BRAND_NAME}] Log buffer ready."]


live_log_handler = LiveLogHandler(maxlen=500)
live_log_handler.setFormatter(
    logging.Formatter("%(asctime)s | %(levelname)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
)

root_logger = logging.getLogger()
root_logger.setLevel(logging.INFO)
if not any(isinstance(h, LiveLogHandler) for h in root_logger.handlers):
    root_logger.addHandler(live_log_handler)

logger = logging.getLogger("AdvanceSanskariQuizBot")

START_TIME = time.monotonic()
RESTART_LOCK = asyncio.Lock()


def record_log(message: str, level: str = "INFO") -> None:
    clean = str(message)
    if level.upper() == "ERROR":
        logger.error(clean)
    elif level.upper() == "WARNING":
        logger.warning(clean)
    else:
        logger.info(clean)


def get_logs(limit: int = 30) -> str:
    lines = live_log_handler.get_recent(limit=limit)
    return "\n".join(lines)


def cleanup_temp_dir(keep_dir: bool = True) -> int:
    removed_count = 0
    try:
        if not TEMP_DIR.exists():
            if keep_dir:
                TEMP_DIR.mkdir(parents=True, exist_ok=True)
            return 0
        for entry in TEMP_DIR.iterdir():
            try:
                if entry.is_dir():
                    shutil.rmtree(entry, ignore_errors=True)
                else:
                    entry.unlink(missing_ok=True)
                removed_count += 1
            except Exception as exc:
                logger.warning(f"Temp delete warning for {entry.name}: {exc}")
        if keep_dir:
            TEMP_DIR.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        logger.error(f"Temp cleanup error: {exc}")
    return removed_count


async def trigger_clean_restart(reason: str = "Quiz completed / stopped", delay_seconds: float = 1.2) -> None:
    async with RESTART_LOCK:
        cleaned = cleanup_temp_dir(keep_dir=True)
        record_log(f"Zero-Storage Cleanup ({cleaned} items removed) & Auto-Restart scheduled: {reason}")
        await asyncio.sleep(max(0.2, delay_seconds))
        os._exit(0)


async def start_health_server(app_state: Dict) -> web.AppRunner:
    async def health_handler(request: web.Request) -> web.Response:
        uptime_sec = int(time.monotonic() - START_TIME)
        payload = {
            "status": "ok",
            "bot": "Advance Sanskari Quiz Bot",
            "brand": BRAND_NAME,
            "owner": OWNER_USERNAME,
            "uptime_seconds": uptime_sec,
            "maintenance_mode": bool(app_state.get("maintenance_mode", False)),
            "sleep_mode": bool(app_state.get("sleep_mode", False)),
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }
        return web.json_response(payload, status=200)

    async def root_handler(request: web.Request) -> web.Response:
        return web.Response(
            text=f"{BRAND_NAME} - Advance Sanskari Quiz Bot is running.",
            status=200,
        )

    web_app = web.Application()
    web_app.router.add_get("/health", health_handler)
    web_app.router.add_get("/", root_handler)

    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=PORT)
    await site.start()
    record_log(f"HTTP /health server listening on 0.0.0.0:{PORT}")
    return runner
