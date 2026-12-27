"""VETENT JR V11.1 - encrypted Google Drive backup via a private Apps Script bridge.

Only AI memory and bot conversation history are snapshotted. The live SQLite
file is not stored on Google Drive and must be restored by the bot's merge command.
"""
import asyncio
import base64
import gzip
import json
import os
import re
import urllib.request
import urllib.error
from datetime import datetime, timezone, timedelta

BACKUP_INTERVAL_SECONDS = max(300, int(os.getenv("DRIVE_BACKUP_INTERVAL_SECONDS", "600")))
LATEST_NAME = "VETENT_JR_FULL_MEMORY_LATEST.vjm.enc"
DAILY_PREFIX = "VETENT_JR_FULL_MEMORY_DAILY_"
MONTHLY_PREFIX = "VETENT_JR_FULL_MEMORY_MONTHLY_"
FORMAT = "vetent-jr-full-conversation-memory"
VERSION = 2
MAX_RESPONSE_BYTES = 45 * 1024 * 1024


def _fernet():
    key = os.getenv("DRIVE_BACKUP_ENCRYPTION_KEY", "").strip()
    if not key:
        raise RuntimeError("Thiếu DRIVE_BACKUP_ENCRYPTION_KEY; từ chối tải backup không mã hóa lên Drive.")
    try:
        from cryptography.fernet import Fernet
        return Fernet(key.encode("ascii"))
    except Exception as exc:
        raise RuntimeError("DRIVE_BACKUP_ENCRYPTION_KEY không hợp lệ hoặc thiếu cryptography.") from exc


def generate_encryption_key():
    from cryptography.fernet import Fernet
    return Fernet.generate_key().decode("ascii")


def _make_snapshot(db, secret_re=None):
    # Snapshot runs on the event loop so writes through the shared connection are serialized.
    memories = [dict(guild_id=int(g), user_id=int(u), kind=str(k), content=str(c), created_at=float(t))
                for g, u, k, c, t in db.execute(
                    "SELECT guild_id,user_id,kind,content,created_at FROM ai_memory ORDER BY id").fetchall()]
    history = [dict(guild_id=int(g), user_id=int(u), role=str(r), content=str(c), created_at=float(t))
               for g, u, r, c, t in db.execute(
                   "SELECT guild_id,user_id,role,content,created_at FROM ai_chat_history ORDER BY id").fetchall()]
    return {"format": FORMAT, "version": VERSION,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "memory_count": len(memories), "history_count": len(history),
            "ai_memory": memories, "ai_chat_history": history}


def _encode_snapshot(snapshot):
    raw = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return _fernet().encrypt(gzip.compress(raw, compresslevel=6, mtime=0))


def _decode_snapshot(payload):
    try:
        raw = gzip.decompress(_fernet().decrypt(payload))
        snapshot = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ValueError("Không thể giải mã backup: sai khóa hoặc tệp bị hỏng.") from exc
    if snapshot.get("format") != FORMAT or snapshot.get("version") != VERSION:
        raise ValueError("Phiên bản/định dạng backup không được hỗ trợ.")
    if not isinstance(snapshot.get("ai_memory"), list) or not isinstance(snapshot.get("ai_chat_history"), list):
        raise ValueError("Cấu trúc dữ liệu backup không hợp lệ.")
    return snapshot


def _bridge_request(payload):
    url = os.getenv("DRIVE_BACKUP_WEBAPP_URL", "").strip()
    token = os.getenv("DRIVE_BACKUP_WEBAPP_TOKEN", "").strip()
    if not url or not token:
        raise RuntimeError("Thiếu DRIVE_BACKUP_WEBAPP_URL hoặc DRIVE_BACKUP_WEBAPP_TOKEN.")
    body = dict(payload)
    body["token"] = token
    request = urllib.request.Request(
        url, data=json.dumps(body, separators=(",", ":")).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST")
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise RuntimeError("Phản hồi Drive vượt giới hạn an toàn 45 MB.")
    except urllib.error.HTTPError as exc:
        detail = exc.read(1000).decode("utf-8", "replace")
        raise RuntimeError(f"Apps Script HTTP {exc.code}: {detail[:500]}") from exc
    except Exception as exc:
        raise RuntimeError(f"Không kết nối được Apps Script: {exc}") from exc
    try:
        result = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise RuntimeError("Apps Script trả về phản hồi không phải JSON; kiểm tra quyền triển khai Web App.") from exc
    if not isinstance(result, dict) or not result.get("ok"):
        raise RuntimeError(str(result.get("error", "Apps Script báo lỗi không xác định."))[:500]
                           if isinstance(result, dict) else "Phản hồi Apps Script không hợp lệ.")
    return result


def _upload_snapshot(snapshot):
    payload = _encode_snapshot(snapshot)
    encoded = base64.b64encode(payload).decode("ascii")
    now = datetime.now(timezone.utc)
    names = [
        LATEST_NAME,
        f"{DAILY_PREFIX}{now:%Y-%m-%d}.vjm.enc",
        f"{MONTHLY_PREFIX}{now:%Y-%m}.vjm.enc",
    ]
    # Send the encrypted payload once; the bridge writes identical bytes under three names.
    result = _bridge_request({"action": "putSnapshots", "names": names,
                              "data": encoded, "dailyRetention": 45})
    return result.get("files", []), len(payload)


def _download_latest_snapshot():
    result = _bridge_request({"action": "getLatest"})
    try:
        payload = base64.b64decode(result["data"], validate=True)
    except Exception as exc:
        raise ValueError("Dữ liệu backup nhận từ Drive không hợp lệ.") from exc
    snapshot = _decode_snapshot(payload)
    return snapshot, result.get("modifiedTime", "unknown")


async def _backup_loop(bot, db, logger):
    await bot.wait_until_ready()
    # First backup immediately; subsequent attempts follow the configured interval.
    while not bot.is_closed():
        try:
            snapshot = _make_snapshot(db)
            result, size = await asyncio.to_thread(_upload_snapshot, snapshot)
            logger.info("V11.1 encrypted Drive backup OK | memory=%d history=%d bytes=%d files=%s",
                        snapshot["memory_count"], snapshot["history_count"], size, result)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("V11.1 Google Drive backup failed; will retry next interval.")
        await asyncio.sleep(BACKUP_INTERVAL_SECONDS)


def start_memory_sync(bot, db, secret_re=None, logger=None):
    missing = [name for name in ("DRIVE_BACKUP_WEBAPP_URL", "DRIVE_BACKUP_WEBAPP_TOKEN",
                                  "DRIVE_BACKUP_ENCRYPTION_KEY") if not os.getenv(name, "").strip()]
    if missing:
        if logger:
            logger.warning("Google Drive backup disabled; missing environment variables: %s", ", ".join(missing))
        return None
    # Validate encryption key before scheduling any upload.
    try:
        _fernet()
    except Exception:
        if logger:
            logger.exception("Google Drive backup disabled because encryption key validation failed.")
        return None
    existing = getattr(bot, "_vetent_drive_backup_task", None)
    if existing and not existing.done():
        return existing
    task = asyncio.create_task(_backup_loop(bot, db, logger))
    bot._vetent_drive_backup_task = task
    if logger:
        logger.info("V11.1 encrypted Google Drive backup scheduled every %d seconds.", BACKUP_INTERVAL_SECONDS)
    return task
