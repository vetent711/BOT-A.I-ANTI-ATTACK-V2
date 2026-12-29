"""MOCHI - encrypted Google Apps Script backup/restore for AI memory and chat history.

Only ai_memory and ai_chat_history are exported. PAC economy data, blacklist,
lockdown state, Discord credentials and all other application tables are excluded.

Required environment variables:
  MOCHI_BACKUP_WEBAPP_URL   Deployed Google Apps Script Web App URL
  MOCHI_BACKUP_TOKEN        Must match the Script Property TOKEN
  MOCHI_BACKUP_ENCRYPTION_KEY  Random secret (32+ characters recommended)

Optional:
  MOCHI_BACKUP_INTERVAL_SECONDS (default 600; minimum 300)
  MOCHI_BACKUP_DAILY_RETENTION  (default 45 days; clamped by Apps Script)

Install the encryption dependency with: pip install cryptography
The Apps Script stores only the encrypted Base64 payload. It never sees plaintext.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import os
import re
import zlib
from datetime import datetime, timezone
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
except ImportError:  # Fail only when backup/restore is invoked; main bot can still start.
    AESGCM = None
    Scrypt = None

BACKUP_PREFIX = "MOCHI_FULL_MEMORY_"
BACKUP_FORMAT = "mochi-ai-memory-backup"
BACKUP_VERSION = 2
BACKUP_MAGIC = b"MOCHIBK1"
SALT_BYTES = 16
NONCE_BYTES = 12
MAX_PLAINTEXT_BYTES = 40 * 1024 * 1024
MAX_ENCRYPTED_CHARS = 45 * 1024 * 1024
HTTP_TIMEOUT_SECONDS = 90

try:
    BACKUP_INTERVAL_SECONDS = max(
        300,
        int(os.getenv("MOCHI_BACKUP_INTERVAL_SECONDS", os.getenv("DRIVE_BACKUP_INTERVAL_SECONDS", "600"))),
    )
except (TypeError, ValueError):
    BACKUP_INTERVAL_SECONDS = 600

try:
    DAILY_RETENTION_DAYS = max(7, min(3650, int(os.getenv("MOCHI_BACKUP_DAILY_RETENTION", "45"))))
except (TypeError, ValueError):
    DAILY_RETENTION_DAYS = 45


def _configuration() -> tuple[str, str, str]:
    url = os.getenv("MOCHI_BACKUP_WEBAPP_URL", "").strip()
    token = os.getenv("MOCHI_BACKUP_TOKEN", "").strip()
    encryption_key = os.getenv("MOCHI_BACKUP_ENCRYPTION_KEY", "").strip()

    if not url or not re.match(r"^https://script\.google\.com/macros/s/[^\s]+/exec$", url):
        raise RuntimeError("MOCHI_BACKUP_WEBAPP_URL thiếu hoặc không phải URL Web App /exec hợp lệ.")
    if not token:
        raise RuntimeError("Thiếu MOCHI_BACKUP_TOKEN trong biến môi trường.")
    if len(encryption_key) < 32:
        raise RuntimeError("MOCHI_BACKUP_ENCRYPTION_KEY cần tối thiểu 32 ký tự ngẫu nhiên.")
    if AESGCM is None or Scrypt is None:
        raise RuntimeError("Thiếu thư viện cryptography. Cài bằng: pip install cryptography")
    return url, token, encryption_key


def _derive_key(secret: str, salt: bytes) -> bytes:
    if Scrypt is None:
        raise RuntimeError("Thiếu thư viện cryptography. Cài bằng: pip install cryptography")
    kdf = Scrypt(salt=salt, length=32, n=2**14, r=8, p=1)
    return kdf.derive(secret.encode("utf-8"))


def _encrypt_snapshot(snapshot: dict[str, Any], secret: str) -> str:
    """Serialize, compress, and AES-256-GCM encrypt a snapshot as Base64 text."""
    if AESGCM is None:
        raise RuntimeError("Thiếu thư viện cryptography. Cài bằng: pip install cryptography")

    raw = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if not raw or len(raw) > MAX_PLAINTEXT_BYTES:
        raise ValueError("Snapshot trống hoặc vượt quá giới hạn 40 MB.")

    compressed = zlib.compress(raw, level=9)
    salt = os.urandom(SALT_BYTES)
    nonce = os.urandom(NONCE_BYTES)
    aad = BACKUP_MAGIC + salt
    ciphertext = AESGCM(_derive_key(secret, salt)).encrypt(nonce, compressed, aad)
    envelope = BACKUP_MAGIC + salt + nonce + ciphertext
    encoded = base64.b64encode(envelope).decode("ascii")

    if len(encoded) > MAX_ENCRYPTED_CHARS:
        raise ValueError("Snapshot mã hóa vượt quá giới hạn truyền tải.")
    return encoded


def _decrypt_snapshot(encoded: str, secret: str) -> dict[str, Any]:
    """Authenticate and decrypt an encrypted snapshot returned by the Web App."""
    if AESGCM is None:
        raise RuntimeError("Thiếu thư viện cryptography. Cài bằng: pip install cryptography")
    if not isinstance(encoded, str) or not encoded or len(encoded) > MAX_ENCRYPTED_CHARS:
        raise ValueError("Dữ liệu backup mã hóa trống hoặc vượt quá giới hạn.")

    try:
        envelope = base64.b64decode(encoded, validate=True)
    except (ValueError, base64.binascii.Error) as exc:
        raise ValueError("Dữ liệu backup không phải Base64 hợp lệ.") from exc

    minimum = len(BACKUP_MAGIC) + SALT_BYTES + NONCE_BYTES + 16
    if len(envelope) < minimum or not envelope.startswith(BACKUP_MAGIC):
        raise ValueError("Không nhận diện được định dạng backup MOCHI đã mã hóa.")

    offset = len(BACKUP_MAGIC)
    salt = envelope[offset:offset + SALT_BYTES]
    offset += SALT_BYTES
    nonce = envelope[offset:offset + NONCE_BYTES]
    offset += NONCE_BYTES
    ciphertext = envelope[offset:]

    try:
        compressed = AESGCM(_derive_key(secret, salt)).decrypt(
            nonce, ciphertext, BACKUP_MAGIC + salt
        )
    except Exception as exc:
        raise ValueError("Không thể xác thực/giải mã backup. Hãy kiểm tra MOCHI_BACKUP_ENCRYPTION_KEY.") from exc

    # Bound decompression so a malformed encrypted object cannot expand without limit.
    try:
        decompressor = zlib.decompressobj()
        raw = decompressor.decompress(compressed, MAX_PLAINTEXT_BYTES + 1)
        if len(raw) > MAX_PLAINTEXT_BYTES or decompressor.unconsumed_tail:
            raise ValueError("Dữ liệu sau giải nén vượt quá giới hạn 40 MB.")
        raw += decompressor.flush()
        if len(raw) > MAX_PLAINTEXT_BYTES:
            raise ValueError("Dữ liệu sau giải nén vượt quá giới hạn 40 MB.")
        if not decompressor.eof or decompressor.unused_data:
            raise ValueError("Luồng nén backup không hoàn chỉnh hoặc có dữ liệu thừa.")
        snapshot = json.loads(raw.decode("utf-8"))
    except (zlib.error, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Nội dung backup bị hỏng hoặc không phải JSON hợp lệ.") from exc

    if (
        not isinstance(snapshot, dict)
        or snapshot.get("format") != BACKUP_FORMAT
        or snapshot.get("version") != BACKUP_VERSION
        or not isinstance(snapshot.get("ai_memory"), list)
        or not isinstance(snapshot.get("ai_chat_history"), list)
    ):
        raise ValueError("Cấu trúc backup không đúng định dạng MOCHI.")
    return snapshot


def _make_snapshot(db, secret_re) -> dict[str, Any]:
    """Read only AI memory/history tables and exclude content matching secret patterns."""
    memories = []
    rows = db.execute(
        """SELECT guild_id, user_id, kind, content, created_at
           FROM ai_memory ORDER BY guild_id, user_id, created_at"""
    ).fetchall()

    for guild_id, user_id, kind, content, created_at in rows:
        content = str(content or "")
        if secret_re.search(content):
            continue
        try:
            created = float(created_at)
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(created):
            continue
        memories.append({
            "guild_id": int(guild_id),
            "user_id": int(user_id),
            "kind": str(kind or "fact")[:30],
            "content": content[:300],
            "created_at": created,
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
        try:
            created = float(created_at)
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(created):
            continue
        history.append({
            "guild_id": int(guild_id),
            "user_id": int(user_id),
            "role": str(role),
            "content": content[:12000],
            "created_at": created,
        })

    return {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "memory_count": len(memories),
        "history_count": len(history),
        "ai_memory": memories,
        "ai_chat_history": history,
    }


def _post_bridge(payload: dict[str, Any]) -> dict[str, Any]:
    """Send a JSON request to the Apps Script Web App and parse its JSON response."""
    url, token, _ = _configuration()
    body = dict(payload)
    body["token"] = token
    encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    request = Request(
        url,
        data=encoded,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "User-Agent": "MOCHI-Backup/2.0",
        },
        method="POST",
    )

    try:
        with urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            response_text = response.read(MAX_ENCRYPTED_CHARS + 1024 * 1024).decode("utf-8")
    except HTTPError as exc:
        detail = exc.read(2000).decode("utf-8", errors="replace")
        raise RuntimeError(f"Apps Script HTTP {exc.code}: {detail[:500]}") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"Không kết nối được Apps Script: {exc}") from exc

    try:
        result = json.loads(response_text)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Apps Script trả về phản hồi không phải JSON.") from exc
    if not isinstance(result, dict):
        raise RuntimeError("Phản hồi Apps Script không hợp lệ.")
    if result.get("ok") is not True:
        raise RuntimeError(str(result.get("error") or "Apps Script từ chối yêu cầu")[:500])
    return result


def _snapshot_names(now: datetime | None = None) -> list[str]:
    now = now or datetime.now(timezone.utc)
    now = now.astimezone(timezone.utc)
    day = now.strftime("%Y-%m-%d")
    month = now.strftime("%Y-%m")
    return [
        f"{BACKUP_PREFIX}LATEST.vjm.enc",
        f"{BACKUP_PREFIX}DAILY_{day}.vjm.enc",
        f"{BACKUP_PREFIX}MONTHLY_{month}.vjm.enc",
    ]


def _upload_snapshot(snapshot: dict[str, Any]) -> tuple[str, list[dict[str, Any]], int]:
    """Encrypt and upload one snapshot as LATEST, DAILY and MONTHLY files."""
    _, _, encryption_key = _configuration()
    encrypted = _encrypt_snapshot(snapshot, encryption_key)
    result = _post_bridge({
        "action": "putSnapshots",
        "names": _snapshot_names(),
        "data": encrypted,
        "dailyRetention": DAILY_RETENTION_DAYS,
    })
    files = result.get("files")
    if not isinstance(files, list) or len(files) != 3:
        raise RuntimeError("Apps Script không xác nhận đủ 3 bản backup.")
    return "uploaded", files, len(encrypted)


def _download_latest_snapshot() -> tuple[dict[str, Any], str]:
    """Fetch, decrypt and validate the newest snapshot from the Apps Script bridge."""
    _, _, encryption_key = _configuration()
    result = _post_bridge({"action": "getLatest"})
    encrypted = result.get("data")
    snapshot = _decrypt_snapshot(encrypted, encryption_key)
    modified = str(result.get("modifiedTime") or "không rõ")
    return snapshot, modified


async def _backup_loop(bot, db, secret_re, logger: logging.Logger) -> None:
    await bot.wait_until_ready()
    while not bot.is_closed():
        try:
            # Take a consistent database snapshot on the event loop. Network I/O
            # and expensive encryption are moved to a worker thread.
            snapshot = _make_snapshot(db, secret_re)
            status, files, size = await asyncio.to_thread(_upload_snapshot, snapshot)
            file_ids = ",".join(str(item.get("id", "?")) for item in files)
            logger.info(
                "MOCHI encrypted Drive backup %s | memories=%d history=%d payload_chars=%d file_ids=%s",
                status,
                snapshot["memory_count"],
                snapshot["history_count"],
                size,
                file_ids,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("MOCHI encrypted Google Drive backup failed; will retry next cycle.")
        await asyncio.sleep(BACKUP_INTERVAL_SECONDS)


def start_memory_sync(bot, db, secret_re, logger, pac_db=None):
    """Start recurring encrypted AI memory/history uploads through the Apps Script bridge."""
    try:
        _configuration()
    except Exception as exc:
        logger.warning("MOCHI Google Drive backup disabled: %s", exc)
        return None

    existing = getattr(bot, "_mochi_drive_backup_task", None)
    if existing and not existing.done():
        return existing

    task = asyncio.create_task(_backup_loop(bot, db, secret_re, logger), name="MOCHI-Drive-Backup")
    bot._mochi_drive_backup_task = task
    logger.info(
        "MOCHI encrypted Google Drive backup scheduled every %d seconds (AI memory/history only; AES-256-GCM).",
        BACKUP_INTERVAL_SECONDS,
    )
    return task
