"""Receives the video chosen in the browser, so that the flicker gates can decode every frame of it on the server.

Only the latest video is kept, in a temporary folder outside the project. It is deleted when the server stops."""
import asyncio
import secrets
from pathlib import Path

import cv2
from fastapi import APIRouter, Depends, HTTPException, Request

from app.camera import local_only
from app.flicker_gate import UPLOAD_DIR

router = APIRouter(prefix="/api/video", tags=["Video upload"])
MAX_BYTES = 4 * 1024 ** 3
SUFFIXES = {".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v"}


def clear(keep: str = "") -> None:
    for p in UPLOAD_DIR.glob("upload-*"):
        if p.name != keep:
            try:
                p.unlink()
            except OSError:  # still open; removed next time
                pass


def _readable(path: Path) -> bool:
    cap = cv2.VideoCapture(str(path))
    try:
        return cap.isOpened() and cap.read()[0]
    finally:
        cap.release()


@router.put("", dependencies=[Depends(local_only)])
async def upload_video(request: Request, name: str):
    suffix = Path(name).suffix.lower()
    if suffix not in SUFFIXES:
        raise HTTPException(400, f"Unsupported video type: {suffix or name}")
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    dest, size = UPLOAD_DIR / f"upload-{secrets.token_hex(8)}{suffix}", 0
    try:
        with open(dest, "wb") as fh:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_BYTES:
                    raise HTTPException(413, "Video is larger than 4 GB.")
                fh.write(chunk)
        if not size:
            raise HTTPException(400, "Empty video.")
        if not await asyncio.to_thread(_readable, dest):
            raise HTTPException(415, "The server cannot decode this video.")
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    from app import main
    if main.active_cat is not None:
        main.active_cat.close_streams()
    clear(keep=dest.name)
    return {"video_name": dest.name}
