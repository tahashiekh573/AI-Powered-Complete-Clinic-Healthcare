"""Secure file storage for uploads.

- Validates size and *content* (magic bytes), not just the extension.
- Stores files outside any public path with random names, partitioned per clinic.
- Files are only served through authenticated, permission-checked endpoints.
"""
import os
import secrets
from pathlib import Path

from fastapi import HTTPException, UploadFile, status

from app.core.config import settings

SIGNATURES = {
    "application/pdf": (b"%PDF",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
}
EXT = {"application/pdf": ".pdf", "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}

IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp"}
DOCUMENT_TYPES = IMAGE_TYPES | {"application/pdf"}


def _sniff(head: bytes) -> str | None:
    for ctype, sigs in SIGNATURES.items():
        if any(head.startswith(s) for s in sigs):
            return ctype
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def upload_root() -> Path:
    root = Path(settings.UPLOAD_DIR).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


async def save_upload(file: UploadFile, subdir: str, allowed: set[str]) -> tuple[str, str, int]:
    """Returns (relative_path, content_type, size)."""
    max_bytes = settings.MAX_UPLOAD_MB * 1024 * 1024
    data = await file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, f"File is larger than {settings.MAX_UPLOAD_MB} MB.")
    if not data:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The uploaded file is empty.")
    ctype = _sniff(data[:16])
    if ctype not in allowed:
        nice = ", ".join(sorted(EXT[a].lstrip(".").upper() for a in allowed))
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, f"Unsupported file type. Allowed: {nice}.")
    safe_sub = "/".join(p for p in subdir.replace("\\", "/").split("/") if p and p not in (".", ".."))
    target_dir = upload_root() / safe_sub
    target_dir.mkdir(parents=True, exist_ok=True)
    name = secrets.token_hex(16) + EXT[ctype]
    (target_dir / name).write_bytes(data)
    return f"{safe_sub}/{name}", ctype, len(data)


def resolve(rel_path: str) -> Path:
    root = upload_root()
    p = (root / rel_path).resolve()
    if root not in p.parents or not p.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "File not found.")
    return p


def delete(rel_path: str | None) -> None:
    if not rel_path:
        return
    try:
        p = resolve(rel_path)
        os.remove(p)
    except HTTPException:
        pass
