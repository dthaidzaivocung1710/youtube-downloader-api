# app.py — audited, production-ready-ish (FastAPI + yt-dlp)
import logging
import os
from typing import List, Dict, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import yt_dlp

# Try to import settings from config.py if you added it (recommended).
try:
    from config import get_settings
    SETTINGS = get_settings()
except Exception:
    SETTINGS = None

# Logging
LOG_LEVEL = getattr(logging, (SETTINGS.log_level.upper() if SETTINGS and getattr(SETTINGS, "log_level", None) else "INFO"))
logging.basicConfig(level=LOG_LEVEL, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("youtube_api_tool")

app = FastAPI(
    title="YouTube Video Info API (audited)",
    description="Lấy title, description, thumbnail và link download (ưu tiên MP4).",
    version="1.1",
)

# CORS: prefer reading allowed origins from settings; fallback to "*" for dev
if SETTINGS:
    allowed = SETTINGS.get_origins()
else:
    allowed = ["*"]  # DEV: change to specific origins in production

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- Pydantic response models -------------------------------------------------
class FormatInfo(BaseModel):
    format_id: Optional[str] = None
    ext: Optional[str] = None
    format_note: Optional[str] = None
    height: Optional[int] = None
    tbr: Optional[float] = None
    filesize: Optional[int] = None
    filesize_approx: Optional[int] = None
    protocol: Optional[str] = None
    vcodec: Optional[str] = None
    acodec: Optional[str] = None
    url: Optional[str] = None

class VideoInfo(BaseModel):
    title: str
    description: str
    download_url: Optional[str] = None
    thumbnail_url: Optional[str] = None
    video_only_url: Optional[str] = None
    audio_only_url: Optional[str] = None
    is_hls: bool = False
    available_formats: Optional[List[FormatInfo]] = []

# --- Helpers -----------------------------------------------------------------
def pick_best_by_score(formats: List[Dict]) -> Optional[Dict]:
    """Return format with best (height, tbr, filesize)."""
    def score(f):
        return (f.get("height") or 0, f.get("tbr") or 0, f.get("filesize") or 0)
    try:
        return max(formats, key=score)
    except ValueError:
        return None

# --- Endpoints ---------------------------------------------------------------
@app.get("/", tags=["root"])
async def root():
    return {"message": "Dùng /info?url=<YOUTUBE_URL> — returns title, description, download_url, thumbnail, formats..."}

@app.get("/info", response_model=VideoInfo, tags=["info"])
async def get_video_info(url: str = Query(..., description="YouTube video URL")):
    if not url:
        raise HTTPException(status_code=400, detail="Missing url parameter")

    # Recommended format selector:
    # Try to get combined MP4 first (video+audio), otherwise bestvideo+audio, fallback best.
    ydl_opts = {
        # Prefer mp4 combined; otherwise try bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best
        "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
        "quiet": True,
        "skip_download": True,
        # Network robustness
        "socket_timeout": 15,   # seconds
        "retries": 3,
        "fragment_retries": 3,
        # do not write files
        # 'cachedir': False  # optional
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as e:
        logger.exception("yt_dlp.extract_info failed")
        raise HTTPException(status_code=400, detail=f"Failed to extract info: {e}")

    # If playlist-like, pick first valid entry
    entry = info
    if isinstance(info, dict) and info.get("entries"):
        entries = info.get("entries")
        # entries may be list or generator, pick first non-None dict
        first = None
        if isinstance(entries, list):
            for e in entries:
                if e:
                    first = e
                    break
        else:
            # iterate safely
            for e in entries:
                if e:
                    first = e
                    break
        entry = first or info

    title = (entry.get("title") or "")[:200]
    description = entry.get("description") or ""
    thumbnail = entry.get("thumbnail") or ""

    formats = entry.get("formats") or []
    # Build available_formats (limit to avoid huge responses)
    available_formats: List[Dict] = []
    for f in formats:
        available_formats.append({
            "format_id": str(f.get("format_id")) if f.get("format_id") is not None else None,
            "ext": f.get("ext"),
            "format_note": f.get("format_note"),
            "height": f.get("height"),
            "tbr": f.get("tbr"),
            "filesize": f.get("filesize"),
            "filesize_approx": f.get("filesize_approx"),
            "protocol": f.get("protocol"),
            "vcodec": f.get("vcodec"),
            "acodec": f.get("acodec"),
            "url": f.get("url"),
        })

    # Keep a reasonable number to send back (UI can request more if needed)
    MAX_FORMATS = 40
    if len(available_formats) > MAX_FORMATS:
        # sort by best (height, tbr) and take top N
        available_formats = sorted(available_formats, key=lambda x: ((x.get("height") or 0), (x.get("tbr") or 0)), reverse=True)[:MAX_FORMATS]

    # --- selection logic (MP4-first, then fallback) --------------------------
    download_url = None
    video_only_url = None
    audio_only_url = None
    is_hls = False

    # progressive MP4 (has both vcodec & acodec)
    progressive_mp4s = [f for f in formats if f.get("ext") == "mp4" and f.get("vcodec") not in (None, "none") and f.get("acodec") not in (None, "none") and f.get("url")]
    if progressive_mp4s:
        best = pick_best_by_score(progressive_mp4s)
        download_url = best.get("url")
    else:
        combined_mp4s = [f for f in formats if f.get("ext") == "mp4" and f.get("url")]
        if combined_mp4s:
            best = pick_best_by_score(combined_mp4s)
            download_url = best.get("url")
        else:
            video_mp4s = [f for f in formats if f.get("ext") == "mp4" and f.get("vcodec") not in (None, "none") and f.get("url")]
            audio_m4as = [f for f in formats if f.get("ext") in ("m4a", "mp4") and f.get("acodec") not in (None, "none") and f.get("url")]
            if video_mp4s and audio_m4as:
                best_video = pick_best_by_score(video_mp4s)
                best_audio = pick_best_by_score(audio_m4as)
                video_only_url = best_video.get("url")
                audio_only_url = best_audio.get("url")
            else:
                # fallback to HLS manifest (m3u8) or any url field
                hls_fmt = next((f for f in formats if (f.get("ext") == "m3u8") or ("m3u8" in (f.get("protocol") or "")) or (f.get("url") and "manifest" in f.get("url"))), None)
                if hls_fmt:
                    download_url = hls_fmt.get("url")
                    is_hls = True
                else:
                    # fallback to entry url if present
                    download_url = entry.get("url") or None

    # final sanity: ensure urls are strings or None
    def ensure_str(u):
        return str(u) if u is not None else None

    result = VideoInfo(
        title=title,
        description=description,
        download_url=ensure_str(download_url),
        thumbnail_url=ensure_str(thumbnail),
        video_only_url=ensure_str(video_only_url),
        audio_only_url=ensure_str(audio_only_url),
        is_hls=bool(is_hls),
        available_formats=[FormatInfo(**f) for f in available_formats]
    )
    logger.debug("Returning info for URL: %s (title=%s, download=%s, hls=%s)", url, title, bool(download_url), is_hls)
    return result
