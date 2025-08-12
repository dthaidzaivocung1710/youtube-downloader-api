# app.py
from typing import List, Dict, Optional
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import yt_dlp

class VideoInfo(BaseModel):
    title: str
    description: str
    # Trường chính mà UI dùng (nếu có progressive mp4 hay combined mp4)
    download_url: Optional[str] = None
    thumbnail_url: Optional[str] = None
    # Nếu không có single mp4 file, chúng ta cung cấp 2 luồng tách rời để client/khác xử lý
    video_only_url: Optional[str] = None
    audio_only_url: Optional[str] = None
    # Nếu URL trả về là HLS manifest (.m3u8) - client có thể stream
    is_hls: bool = False
    # Danh sách format rút gọn (để UI hiển thị lựa chọn)
    available_formats: Optional[List[Dict]] = None

app = FastAPI(
    title="YouTube Video Info API (MP4-first)",
    description="Lấy title, description, thumbnail, và cố gắng trả về MP4 download URL; fallback: video/audio URLs or HLS.",
    version="1.0",
)

# CORS: cho phép frontend truy cập. Trong production, hãy giới hạn allow_origins cho an toàn.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # DEV: cho phép mọi origin; PRODUCTION: set origin cụ thể
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/")
async def root():
    return {
        "message": "Dùng /info?url=<YOUTUBE_URL>. Trả về title, description, download_url (ưu tiên MP4), thumbnail_url, ..."
    }

@app.get("/info", response_model=VideoInfo)
async def get_video_info(url: str = Query(..., description="YouTube video URL")):
    """
    Trả về thông tin video. Logic chọn URL:
      1) Ưu tiên progressive MP4 (ext='mp4' và có cả audio+video).
      2) Nếu không có progressive MP4, tìm combined MP4 nếu có.
      3) Nếu vẫn không, trả về best video-only (mp4 nếu có) + best audio-only (m4a) để client biết.
      4) Cuối cùng fallback sang HLS (.m3u8) nếu đó là format duy nhất.
    """
    # Format selector: ưu tiên MP4 (video+audio), hoặc merge bestvideo+bestaudio nếu có
    # (yt-dlp format selector; tuy nhiên extract_info có thể liệt kê nhiều formats).
    ydl_opts = {
        'format': 'bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]',
        'quiet': True,
        'skip_download': True,
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to extract info: {e}")

    # Nếu đây là một playlist/object với entries, lấy entry đầu tiên (thường dùng link video đơn lẻ)
    entry = info
    if isinstance(info, dict) and info.get('entries'):
        # entries có thể là generator/iterator - lấy phần tử đầu nếu có
        entries = info.get('entries')
        if isinstance(entries, list) and entries:
            entry = entries[0]
        else:
            # cố gắng lấy first via iterator
            try:
                entry = next(iter(entries))
            except Exception:
                entry = info

    title = entry.get('title', '') or ''
    description = entry.get('description', '') or ''
    thumbnail = entry.get('thumbnail', '') or ''

    formats = entry.get('formats', []) or []
    # Chuẩn bị danh sách format rút gọn để trả về cho UI (không gửi quá nhiều trường)
    available_formats = []
    for f in formats:
        available_formats.append({
            "format_id": f.get("format_id"),
            "ext": f.get("ext"),
            "format_note": f.get("format_note"),
            "height": f.get("height"),
            "tbr": f.get("tbr"),
            "filesize": f.get("filesize"),
            "protocol": f.get("protocol"),
            "url": f.get("url"),
        })

    # 1) Tìm progressive MP4 (có cả vcodec & acodec)
    progressive_mp4s = [
        f for f in formats
        if f.get('ext') == 'mp4' and f.get('vcodec') != 'none' and f.get('acodec') != 'none' and f.get('url')
    ]
    def score_format(f):
        # ưu tiên height > tbr > filesize
        return (f.get('height') or 0, f.get('tbr') or 0, f.get('filesize') or 0)

    download_url = None
    video_only_url = None
    audio_only_url = None
    is_hls = False

    if progressive_mp4s:
        best = max(progressive_mp4s, key=score_format)
        download_url = best.get('url')
    else:
        # 2) Tìm combined MP4 (một số site có combined mp4)
        combined_mp4s = [f for f in formats if f.get('ext') == 'mp4' and f.get('url')]
        if combined_mp4s:
            best = max(combined_mp4s, key=score_format)
            download_url = best.get('url')
        else:
            # 3) Tìm video-only mp4 + audio-only m4a
            video_mp4s = [f for f in formats if f.get('ext') == 'mp4' and f.get('vcodec') != 'none' and f.get('url')]
            audio_m4as = [f for f in formats if f.get('ext') in ('m4a', 'mp4') and f.get('acodec') != 'none' and f.get('url')]
            if video_mp4s and audio_m4as:
                best_video = max(video_mp4s, key=score_format)
                best_audio = max(audio_m4as, key=lambda x: (x.get('tbr') or 0, x.get('filesize') or 0))
                video_only_url = best_video.get('url')
                audio_only_url = best_audio.get('url')
            else:
                # 4) fallback: tìm format HLS / m3u8
                hls_fmt = next((
                    f for f in formats
                    if (f.get('ext') == 'm3u8') or ('m3u8' in (f.get('protocol') or '')) or ('manifest' in (f.get('url') or ''))
                ), None)
                if hls_fmt:
                    download_url = hls_fmt.get('url')
                    is_hls = True
                else:
                    # Không tìm ra format phù hợp -> trả URL chung nếu có (may be manifest or other)
                    download_url = entry.get('url') or None

    return VideoInfo(
        title=title,
        description=description,
        download_url=download_url,
        thumbnail_url=thumbnail,
        video_only_url=video_only_url,
        audio_only_url=audio_only_url,
        is_hls=is_hls,
        available_formats=available_formats
    )
