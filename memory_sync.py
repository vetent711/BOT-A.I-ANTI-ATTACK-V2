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
VERSION = 3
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


def _rows_as_dicts(conn, table):
    # Table names are hard-coded by the caller, never user supplied.
    columns = [row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]
    if not columns:
        return []
    return [dict(zip(columns, row)) for row in conn.execute(f"SELECT {','.join(columns)} FROM {table}").fetchall()]


def _make_snapshot(db, secret_re=None, pac_db=None):
    # Snapshot runs on the event loop so writes through the shared connection are serialized.
    memories = [dict(guild_id=int(g), user_id=int(u), kind=str(k), content=str(c), created_at=float(t))
                for g, u, k, c, t in db.execute(
                    "SELECT guild_id,user_id,kind,content,created_at FROM ai_memory ORDER BY id").fetchall()]
    history = [dict(guild_id=int(g), user_id=int(u), role=str(r), content=str(c), created_at=float(t))
               for g, u, r, c, t in db.execute(
                   "SELECT guild_id,user_id,role,content,created_at FROM ai_chat_history ORDER BY id").fetchall()]
    # Back up application state, not every Discord message. This includes AI memory,
    # AI conversations, security/lockdown records, feedback and PAC economy data.
    extra_state = {
        "blacklist": _rows_as_dicts(db, "blacklist"),
        "lockdown_backup": _rows_as_dicts(db, "lockdown_backup"),
        "ai_feedback": _rows_as_dicts(db, "ai_feedback"),
    }
    if pac_db is not None:
        for table in ("users", "items", "guild_xp", "level_off"):
            extra_state[table] = _rows_as_dicts(pac_db, table)
    return {"format": FORMAT, "version": VERSION,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "memory_count": len(memories), "history_count": len(history),
            "extra_record_count": sum(len(v) for v in extra_state.values()),
            "ai_memory": memories, "ai_chat_history": history,
            "extra_state": extra_state}


def _encode_snapshot(snapshot):
    raw = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return _fernet().encrypt(gzip.compress(raw, compresslevel=6, mtime=0))


def _decode_snapshot(payload):
    try:
        raw = gzip.decompress(_fernet().decrypt(payload))
        snapshot = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ValueError("Không thể giải mã backup: sai khóa hoặc tệp bị hỏng.") from exc
    if snapshot.get("format") != FORMAT or snapshot.get("version") not in (2, VERSION):
        raise ValueError("Phiên bản/định dạng backup không được hỗ trợ.")
    snapshot.setdefault("extra_state", {})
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
        from urllib.parse import urlparse

        # Identify the URL/host where the HTTP error was raised.
        final_url = exc.geturl() or url
        final_host = urlparse(final_url).netloc
        redirected = final_url != url

        # Read a bounded error body and redact the bridge token before logging.
        detail = exc.read(1000).decode("utf-8", "replace")
        clean_detail = detail.replace(token, "[REDACTED]")[:300]

        raise RuntimeError(
            f"Apps Script HTTP {exc.code} | "
            f"host={final_host} | "
            f"redirected={redirected} | "
            f"detail={clean_detail}"
        ) from exc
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


async def _backup_loop(bot, db, logger, pac_db=None):
    await bot.wait_until_ready()
    # First backup immediately; subsequent attempts follow the configured interval.
    while not bot.is_closed():
        try:
            snapshot = _make_snapshot(db, pac_db=pac_db)
            result, size = await asyncio.to_thread(_upload_snapshot, snapshot)
            logger.info("V11.2 encrypted Drive backup OK | memory=%d history=%d extra_records=%d bytes=%d files=%s",
                        snapshot["memory_count"], snapshot["history_count"],
                        snapshot.get("extra_record_count", 0), size, result)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("V11.1 Google Drive backup failed; will retry next interval.")
        await asyncio.sleep(BACKUP_INTERVAL_SECONDS)


def start_memory_sync(bot, db, secret_re=None, logger=None, pac_db=None):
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
    task = asyncio.create_task(_backup_loop(bot, db, logger, pac_db=pac_db))
    bot._vetent_drive_backup_task = task
    if logger:
        logger.info("V11.2 encrypted Google Drive backup scheduled every %d seconds.", BACKUP_INTERVAL_SECONDS)
    return task
