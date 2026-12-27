"""VETENT JR V11 - encrypted, versioned Google Drive backup for AI memory.

The live database remains SQLite on the bot's persistent disk. Drive stores
compressed, authenticated-encrypted snapshots; it is not the live database.
"""
import asyncio
import gzip
import io
import json
import os
import re
from datetime import datetime, timezone, timedelta

BACKUP_INTERVAL_SECONDS = max(300, int(os.getenv("DRIVE_BACKUP_INTERVAL_SECONDS", "600")))
LATEST_NAME = "VETENT_JR_FULL_MEMORY_LATEST.vjm.enc"
DAILY_PREFIX = "VETENT_JR_FULL_MEMORY_DAILY_"
MONTHLY_PREFIX = "VETENT_JR_FULL_MEMORY_MONTHLY_"
FORMAT = "vetent-jr-full-conversation-memory"
VERSION = 2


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
    # Called on the bot event loop so all writes on the shared SQLite connection
    # are serialized with this read snapshot.
    memories = [dict(guild_id=int(g), user_id=int(u), kind=str(k), content=str(c), created_at=float(t))
                for g, u, k, c, t in db.execute(
                    "SELECT guild_id,user_id,kind,content,created_at FROM ai_memory ORDER BY id").fetchall()]
    history = [dict(guild_id=int(g), user_id=int(u), role=str(r), content=str(c), created_at=float(t))
               for g, u, r, c, t in db.execute(
                   "SELECT guild_id,user_id,role,content,created_at FROM ai_chat_history ORDER BY id").fetchall()]
    return {
        "format": FORMAT, "version": VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "memory_count": len(memories), "history_count": len(history),
        "ai_memory": memories, "ai_chat_history": history,
    }


def _encode_snapshot(snapshot):
    raw = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    compressed = gzip.compress(raw, compresslevel=6, mtime=0)
    return _fernet().encrypt(compressed)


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


def _drive_service():
    credentials_json = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not credentials_json:
        raise RuntimeError("Thiếu GOOGLE_SERVICE_ACCOUNT_JSON.")
    from google.oauth2.service_account import Credentials
    from googleapiclient.discovery import build
    info = json.loads(credentials_json)
    credentials = Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/drive"])
    return build("drive", "v3", credentials=credentials, cache_discovery=False)


def _find_file(service, name, folder_id):
    escaped = name.replace("'", r"\'")
    query = f"name='{escaped}' and trashed=false"
    if folder_id:
        query += f" and '{folder_id}' in parents"
    result = service.files().list(q=query, pageSize=20,
        fields="files(id,name,modifiedTime)", orderBy="modifiedTime desc").execute()
    files = result.get("files", [])
    return files[0] if files else None


def _upload(service, name, payload, folder_id):
    from googleapiclient.http import MediaIoBaseUpload
    media = MediaIoBaseUpload(io.BytesIO(payload), mimetype="application/octet-stream", resumable=True)
    existing = _find_file(service, name, folder_id)
    if existing:
        result = service.files().update(fileId=existing["id"], media_body=media,
                                       fields="id,name,modifiedTime").execute()
        return "updated", result["id"]
    metadata = {"name": name}
    if folder_id:
        metadata["parents"] = [folder_id]
    result = service.files().create(body=metadata, media_body=media,
                                    fields="id,name,modifiedTime").execute()
    return "created", result["id"]


def _upload_snapshot(snapshot):
    service = _drive_service()
    folder_id = os.getenv("GOOGLE_DRIVE_FOLDER_ID", "").strip()
    payload = _encode_snapshot(snapshot)
    now = datetime.now(timezone.utc)
    results = []
    results.append((LATEST_NAME, *_upload(service, LATEST_NAME, payload, folder_id)))
    daily_name = f"{DAILY_PREFIX}{now:%Y-%m-%d}.vjm.enc"
    results.append((daily_name, *_upload(service, daily_name, payload, folder_id)))
    monthly_name = f"{MONTHLY_PREFIX}{now:%Y-%m}.vjm.enc"
    results.append((monthly_name, *_upload(service, monthly_name, payload, folder_id)))
    _prune_old_daily(service, folder_id, now)
    return results, len(payload)


def _prune_old_daily(service, folder_id, now):
    # Keep 45 daily snapshots; monthly snapshots are retained separately.
    query = f"name contains '{DAILY_PREFIX}' and trashed=false"
    if folder_id:
        query += f" and '{folder_id}' in parents"
    page = service.files().list(q=query, pageSize=1000,
        fields="files(id,name,createdTime)", orderBy="createdTime desc").execute()
    cutoff = now - timedelta(days=45)
    for item in page.get("files", []):
        match = re.search(r"(\d{4}-\d{2}-\d{2})", item.get("name", ""))
        if match:
            try:
                date = datetime.strptime(match.group(1), "%Y-%m-%d").replace(tzinfo=timezone.utc)
                if date < cutoff:
                    service.files().delete(fileId=item["id"]).execute()
            except (ValueError, Exception):
                continue


def _download_latest_snapshot():
    service = _drive_service()
    folder_id = os.getenv("GOOGLE_DRIVE_FOLDER_ID", "").strip()
    item = _find_file(service, LATEST_NAME, folder_id)
    if not item:
        raise FileNotFoundError("Không tìm thấy bản backup mới nhất trên Google Drive.")
    request = service.files().get_media(fileId=item["id"])
    from googleapiclient.http import MediaIoBaseDownload
    buffer = io.BytesIO()
    downloader = MediaIoBaseDownload(buffer, request)
    done = False
    while not done:
        _, done = downloader.next_chunk()
    snapshot = _decode_snapshot(buffer.getvalue())
    return snapshot, item.get("modifiedTime", "unknown")


async def _backup_loop(bot, db, logger):
    await bot.wait_until_ready()
    while not bot.is_closed():
        try:
            snapshot = _make_snapshot(db)
            result, size = await asyncio.to_thread(_upload_snapshot, snapshot)
            logger.info("V11 Drive backup OK | memory=%d history=%d encrypted_bytes=%d files=%s",
                        snapshot["memory_count"], snapshot["history_count"], size, result)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("V11 Google Drive backup failed; will retry next interval.")
        await asyncio.sleep(BACKUP_INTERVAL_SECONDS)


def start_memory_sync(bot, db, secret_re=None, logger=None):
    if not os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip():
        if logger:
            logger.warning("Google Drive backup disabled: GOOGLE_SERVICE_ACCOUNT_JSON is missing.")
        return None
    if not os.getenv("DRIVE_BACKUP_ENCRYPTION_KEY", "").strip():
        if logger:
            logger.error("Google Drive backup disabled: DRIVE_BACKUP_ENCRYPTION_KEY is missing; refusing plaintext backup.")
        return None
    existing = getattr(bot, "_vetent_drive_backup_task", None)
    if existing and not existing.done():
        return existing
    task = asyncio.create_task(_backup_loop(bot, db, logger))
    bot._vetent_drive_backup_task = task
    if logger:
        logger.info("V11 encrypted Google Drive backup scheduled every %d seconds.", BACKUP_INTERVAL_SECONDS)
    return task
