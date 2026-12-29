"""VETENT JR - Google Drive backup/restore for AI memory and chat history.

This module deliberately backs up only ai_memory and ai_chat_history.
It does NOT back up PAC economy data, blacklist, lockdown state, Discord tokens,
or other application tables. The JSON object is uploaded without application-
level encryption; keep the Drive folder private and share it only with trusted
accounts. Credentials are read from environment variables, never source code.
"""

import asyncio
import io
import json
import os
from datetime import datetime, timezone


BACKUP_FILENAME = "VETENT_JR_AI_MEMORY_BACKUP.json"

try:
    BACKUP_INTERVAL_SECONDS = max(300, int(os.getenv("DRIVE_BACKUP_INTERVAL_SECONDS", "600")))
except (TypeError, ValueError):
    BACKUP_INTERVAL_SECONDS = 600


def _drive_service():
    """Create an authenticated Drive API client using the service-account JSON env var."""
    credentials_json = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not credentials_json:
        raise RuntimeError("Thiếu GOOGLE_SERVICE_ACCOUNT_JSON trên Render.")
    try:
        info = json.loads(credentials_json)
    except json.JSONDecodeError as exc:
        raise RuntimeError("GOOGLE_SERVICE_ACCOUNT_JSON không phải JSON hợp lệ.") from exc
    if not isinstance(info, dict):
        raise RuntimeError("GOOGLE_SERVICE_ACCOUNT_JSON phải là một JSON object.")

    from google.oauth2.service_account import Credentials
    from googleapiclient.discovery import build

    credentials = Credentials.from_service_account_info(
        info,
        scopes=["https://www.googleapis.com/auth/drive"],
    )
    return build("drive", "v3", credentials=credentials, cache_discovery=False)


def _backup_query():
    folder_id = os.getenv("GOOGLE_DRIVE_FOLDER_ID", "").strip()
    escaped_name = BACKUP_FILENAME.replace("\\", "\\\\").replace("'", r"\'")
    query = f"name='{escaped_name}' and trashed=false"
    if folder_id:
        escaped_folder = folder_id.replace("\\", "\\\\").replace("'", r"\'")
        query += f" and '{escaped_folder}' in parents"
    return query


def _find_latest_backup(service):
    result = service.files().list(
        q=_backup_query(),
        pageSize=20,
        fields="files(id,name,modifiedTime,mimeType)",
        orderBy="modifiedTime desc",
        supportsAllDrives=True,
        includeItemsFromAllDrives=True,
    ).execute()
    files = result.get("files") or []
    return files[0] if files else None


def _make_snapshot(db, secret_re):
    """Read only AI memory/history tables and omit content matching secret patterns."""
    memories = []
    rows = db.execute(
        """SELECT guild_id, user_id, kind, content, created_at
           FROM ai_memory ORDER BY guild_id, user_id, created_at"""
    ).fetchall()
    for guild_id, user_id, kind, content, created_at in rows:
        content = str(content or "")
        if not secret_re.search(content):
            memories.append({
                "guild_id": int(guild_id),
                "user_id": int(user_id),
                "kind": str(kind or "fact")[:30],
                "content": content[:300],
                "created_at": float(created_at),
            })

    history = []
    rows = db.execute(
        """SELECT guild_id, user_id, role, content, created_at
           FROM ai_chat_history ORDER BY guild_id, user_id, id"""
    ).fetchall()
    for guild_id, user_id, role, content, created_at in rows:
        content = str(content or "")
        if role not in ("user", "model") or secret_re.search(content):
            continue
        history.append({
            "guild_id": int(guild_id),
            "user_id": int(user_id),
            "role": str(role),
            "content": content[:12000],
            "created_at": float(created_at),
        })

    return {
        "format": "vetent-jr-ai-memory-backup",
        "version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "memory_count": len(memories),
        "history_count": len(history),
        "ai_memory": memories,
        "ai_chat_history": history,
    }


def _upload_snapshot(snapshot):
    """Create or update the latest JSON backup in the configured Drive folder."""
    from googleapiclient.http import MediaIoBaseUpload

    service = _drive_service()
    payload = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    media = MediaIoBaseUpload(
        io.BytesIO(payload),
        mimetype="application/json",
        resumable=True,
    )
    found = _find_latest_backup(service)

    if found:
        file_id = found["id"]
        service.files().update(
            fileId=file_id,
            media_body=media,
            fields="id,name,modifiedTime",
            supportsAllDrives=True,
        ).execute()
        return "updated", file_id, len(payload)

    metadata = {"name": BACKUP_FILENAME, "mimeType": "application/json"}
    folder_id = os.getenv("GOOGLE_DRIVE_FOLDER_ID", "").strip()
    if folder_id:
        metadata["parents"] = [folder_id]
    created = service.files().create(
        body=metadata,
        media_body=media,
        fields="id,name,modifiedTime",
        supportsAllDrives=True,
    ).execute()
    return "created", created["id"], len(payload)


def _download_latest_snapshot():
    """Download and validate the latest AI-only backup. Returns (snapshot, modified_time)."""
    from googleapiclient.http import MediaIoBaseDownload

    service = _drive_service()
    found = _find_latest_backup(service)
    if not found:
        raise FileNotFoundError(
            f"Không tìm thấy {BACKUP_FILENAME} trong thư mục Google Drive đã cấu hình."
        )

    request = service.files().get_media(
        fileId=found["id"],
        supportsAllDrives=True,
    )
    buffer = io.BytesIO()
    downloader = MediaIoBaseDownload(buffer, request, chunksize=4 * 1024 * 1024)
    done = False
    max_bytes = 50 * 1024 * 1024
    while not done:
        _, done = downloader.next_chunk()
        if buffer.tell() > max_bytes:
            raise ValueError("Backup Drive vượt quá giới hạn 50 MB.")
    raw = buffer.getvalue()
    try:
        snapshot = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Không đọc được JSON backup trên Google Drive.") from exc

    if (
        not isinstance(snapshot, dict)
        or snapshot.get("format") != "vetent-jr-ai-memory-backup"
        or snapshot.get("version") != 1
        or not isinstance(snapshot.get("ai_memory"), list)
        or not isinstance(snapshot.get("ai_chat_history"), list)
    ):
        raise ValueError("Backup Drive không đúng định dạng VETENT JR hoặc đã bị hỏng.")

    return snapshot, found.get("modifiedTime") or "không rõ"


async def _backup_loop(bot, db, secret_re, logger):
    await bot.wait_until_ready()
    while not bot.is_closed():
        try:
            # Read SQLite on the event loop under ThreadSafeDB's lock; perform
            # blocking Google API work in a worker thread.
            snapshot = _make_snapshot(db, secret_re)
            status, file_id, size = await asyncio.to_thread(_upload_snapshot, snapshot)
            logger.info(
                "Google Drive AI memory backup %s | memories=%d history=%d bytes=%d file_id=%s",
                status,
                snapshot["memory_count"],
                snapshot["history_count"],
                size,
                file_id,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Google Drive AI memory backup failed; will retry later.")
        await asyncio.sleep(BACKUP_INTERVAL_SECONDS)


def start_memory_sync(bot, db, secret_re, logger, pac_db=None):
    """Start a one-way recurring upload of AI memory/history. `pac_db` is ignored for compatibility."""
    if not os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip():
        logger.warning(
            "Google Drive backup is disabled: GOOGLE_SERVICE_ACCOUNT_JSON is not configured."
        )
        return None

    existing = getattr(bot, "_vetent_drive_backup_task", None)
    if existing and not existing.done():
        return existing

    task = asyncio.create_task(_backup_loop(bot, db, secret_re, logger))
    bot._vetent_drive_backup_task = task
    logger.info(
        "Google Drive AI memory backup scheduled every %d seconds (AI memory/history only; unencrypted JSON).",
        BACKUP_INTERVAL_SECONDS,
    )
    return task
