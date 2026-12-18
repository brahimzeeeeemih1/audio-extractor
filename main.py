"""فاصل الصوت — استخراج الصوت من روابط فيديوهات التواصل الاجتماعي العمومية.

FastAPI + yt-dlp + ffmpeg. بلا قاعدة بيانات وبلا حسابات:
الملفات مؤقتة وتُحذف بعد التحميل أو بعد 30 دقيقة.
روابط عمومية فقط، بلا كوكيز وبلا تجاوز تسجيل دخول أو حظر.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from collections import defaultdict, deque
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
TMP_DIR = Path(os.environ.get("AUDIO_TMP_DIR", tempfile.gettempdir())) / "fasil-alsawt"
TMP_DIR.mkdir(parents=True, exist_ok=True)

MAX_DURATION = 30 * 60          # 30 دقيقة كحد أقصى لمدة الفيديو
FILE_TTL = 30 * 60              # حذف الملفات المؤقتة بعد 30 دقيقة
META_TIMEOUT = 60
DOWNLOAD_TIMEOUT = 240
CONVERT_TIMEOUT = 180
RATE_LIMIT = int(os.environ.get("RATE_LIMIT_PER_HOUR", "20"))  # استخراج/ساعة لكل IP

ALLOWED_HOSTS = (
    "youtube.com", "youtu.be", "tiktok.com", "instagram.com",
    "facebook.com", "fb.watch", "x.com", "twitter.com",
)
FORMATS = {"mp3", "wav", "m4a"}
QUALITIES = {128, 192, 320}
MEDIA_TYPES = {"mp3": "audio/mpeg", "wav": "audio/wav", "m4a": "audio/mp4"}

app = FastAPI(title="فاصل الصوت", docs_url=None, redoc_url=None, openapi_url=None)

# سجل الملفات الجاهزة: id -> {path, filename, created}
_files: dict[str, dict] = {}
# حد معدل بسيط في الذاكرة: ip -> أوقات الطلبات
_hits: dict[str, deque] = defaultdict(deque)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' https: data:; media-src 'self'; "
        "style-src 'self' 'unsafe-inline'; script-src 'self'; base-uri 'self'; "
        "form-action 'self'; frame-ancestors 'none'",
    )
    return response


class ExtractRequest(BaseModel):
    url: str = Field(min_length=8, max_length=2048)
    format: str = "mp3"
    quality: int = 192
    start: float | None = None
    end: float | None = None


class ExtractError(Exception):
    def __init__(self, message: str, status: int = 422):
        self.message = message
        self.status = status


def validate_url(raw: str) -> str:
    url = raw.strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ExtractError("الرابط غير صالح. الصق رابط فيديو كامل يبدأ بـ https://")
    if parsed.username or parsed.password:
        raise ExtractError("الرابط غير مقبول.")
    host = parsed.hostname.lower().rstrip(".")
    if not any(host == h or host.endswith("." + h) for h in ALLOWED_HOSTS):
        raise ExtractError(
            "هذه المنصة غير مدعومة. الروابط المدعومة: YouTube وTikTok وInstagram وFacebook وX فقط."
        )
    return url


def validate_options(req: ExtractRequest) -> None:
    if req.format not in FORMATS:
        raise ExtractError("الصيغة غير مدعومة. اختر MP3 أو WAV أو M4A.")
    if req.quality not in QUALITIES:
        raise ExtractError("الجودة غير مدعومة. اختر 128 أو 192 أو 320.")
    for value in (req.start, req.end):
        if value is not None and not (0 <= value <= MAX_DURATION):
            raise ExtractError("وقت القص خارج الحدود المسموحة.")
    if req.start is not None and req.end is not None and req.end <= req.start:
        raise ExtractError("وقت النهاية لازم يكون بعد وقت البداية.")


def map_ytdlp_error(stderr: str) -> str:
    s = stderr.lower()
    # فحص الروبوت أولا: رسالة يوتيوب "Sign in to confirm you're not a bot"
    # تحتوي "sign in" لكنها حظر IP للسيرفر، لا فيديو خاص.
    if any(k in s for k in ("not a bot", "sign in to confirm", "confirm you’re not a bot", "confirm you're not a bot")):
        return "المنصة حظرت IP تاع السيرفر وطلبت تأكيد «ماشي روبوت». الرابط سليم، المشكلة من الاستضافة. جرّب منصة أخرى أو عاود بعد شوية."
    if any(k in s for k in ("copyright", "blocked in your country", "geo", "not available in your country")):
        return "الفيديو محظور في بلد السيرفر بسبب الحقوق أو المنطقة."
    if any(k in s for k in ("sign in", "login required", "log in", "cookies", "private video", "this video is private", "age-restricted", "confirm your age")):
        return "هذا الفيديو خاص أو يحتاج تسجيل دخول، والموقع يخدم الروابط العمومية فقط."
    if any(k in s for k in ("403", "forbidden", "blocked", "too many requests", "429", "rate-limit", "rate limit")):
        return "المنصة حظرت طلب السيرفر مؤقتا. جرّب بعد شوية، وإذا تكرر الحظر فالمشكلة من IP الاستضافة لا من الرابط."
    if any(k in s for k in ("unavailable", "removed", "deleted", "does not exist", "not found", "404")):
        return "الفيديو غير متاح: ممكن تحذف أو الرابط غلط."
    if "unsupported url" in s:
        return "هذا الرابط لا يحتوي فيديو قابلا للاستخراج."
    return "تعذّر جلب الفيديو من هذا الرابط. تأكد أنه عمومي وجرّب مرة أخرى."


def run(cmd: list[str], timeout: int) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ExtractError("طال الانتظار أكثر من اللازم. جرّب فيديو أقصر أو أعد المحاولة.", 504)
    except FileNotFoundError:
        raise ExtractError("أداة لازمة غير مثبّتة على السيرفر.", 500)


def ytdlp_cmd() -> list[str]:
    exe = shutil.which("yt-dlp")
    return [exe] if exe else [sys.executable, "-m", "yt_dlp"]


def cleanup_old() -> None:
    now = time.time()
    for fid, info in list(_files.items()):
        if now - info["created"] > FILE_TTL:
            Path(info["path"]).unlink(missing_ok=True)
            _files.pop(fid, None)
    for path in TMP_DIR.glob("*"):
        try:
            if path.is_file() and now - path.stat().st_mtime > FILE_TTL:
                path.unlink(missing_ok=True)
        except OSError:
            pass


def safe_filename(title: str, ext: str) -> str:
    name = re.sub(r"[^\w\s\u0600-\u06FF-]", "", title, flags=re.UNICODE).strip()
    name = re.sub(r"\s+", "-", name)[:80].strip("-") or "audio"
    return f"{name}.{ext}"


def check_rate_limit(ip: str) -> None:
    now = time.time()
    hits = _hits[ip]
    while hits and now - hits[0] > 3600:
        hits.popleft()
    if len(hits) >= RATE_LIMIT:
        raise ExtractError("وصلت لحد الاستخراج لهذه الساعة. جرّب بعد شوية.", 429)
    hits.append(now)


@app.get("/api/health")
def health():
    try:
        import yt_dlp  # noqa: F401
        ytdlp_ok = True
    except ImportError:
        ytdlp_ok = shutil.which("yt-dlp") is not None
    return {
        "ok": True,
        "service": "fasil-alsawt",
        "ffmpeg": shutil.which("ffmpeg") is not None,
        "yt_dlp": ytdlp_ok,
    }


@app.post("/api/extract")
def extract(req: ExtractRequest, request: Request):
    cleanup_old()
    try:
        url = validate_url(req.url)
        validate_options(req)
        check_rate_limit(request.client.host if request.client else "unknown")

        # 1) بيانات الفيديو أولا، بلا تحميل
        meta_proc = run(
            ytdlp_cmd() + ["--no-playlist", "--skip-download", "--dump-single-json",
                           "--no-warnings", url],
            META_TIMEOUT,
        )
        if meta_proc.returncode != 0:
            raise ExtractError(map_ytdlp_error(meta_proc.stderr))
        try:
            meta = json.loads(meta_proc.stdout)
        except json.JSONDecodeError:
            raise ExtractError("تعذّرت قراءة بيانات الفيديو من المنصة.")
        duration = meta.get("duration") or 0
        if duration and duration > MAX_DURATION:
            raise ExtractError("الفيديو طويل جدا. الحد الأقصى 30 دقيقة.")
        if req.end is not None and duration and req.start is not None and req.start >= duration:
            raise ExtractError("وقت بداية القص بعد نهاية الفيديو.")

        # 2) تحميل أفضل مسار صوتي فقط
        job = uuid.uuid4().hex
        src_template = str(TMP_DIR / f"{job}-src.%(ext)s")
        dl_proc = run(
            ytdlp_cmd() + ["--no-playlist", "--no-warnings", "-f", "bestaudio/best",
                           "--max-filesize", "200M", "-o", src_template, url],
            DOWNLOAD_TIMEOUT,
        )
        sources = sorted(TMP_DIR.glob(f"{job}-src.*"))
        if dl_proc.returncode != 0 or not sources:
            for s in sources:
                s.unlink(missing_ok=True)
            raise ExtractError(map_ytdlp_error(dl_proc.stderr))
        source = sources[0]

        # 3) قص وتحويل بـffmpeg
        out_path = TMP_DIR / f"{job}.{req.format}"
        cmd = ["ffmpeg", "-y", "-v", "error"]
        if req.start:
            cmd += ["-ss", str(req.start)]
        if req.end is not None:
            cmd += ["-t", str(req.end - (req.start or 0))]
        cmd += ["-i", str(source), "-vn"]
        if req.format == "mp3":
            cmd += ["-codec:a", "libmp3lame", "-b:a", f"{req.quality}k"]
        elif req.format == "m4a":
            cmd += ["-codec:a", "aac", "-b:a", f"{req.quality}k"]
        else:
            cmd += ["-codec:a", "pcm_s16le"]
        cmd += [str(out_path)]
        conv = run(cmd, CONVERT_TIMEOUT)
        source.unlink(missing_ok=True)
        if conv.returncode != 0 or not out_path.exists() or out_path.stat().st_size == 0:
            out_path.unlink(missing_ok=True)
            raise ExtractError("فشل تحويل الصوت. جرّب صيغة أخرى.", 500)

        title = (meta.get("title") or "بدون عنوان").strip()
        _files[job] = {
            "path": str(out_path),
            "filename": safe_filename(title, req.format),
            "created": time.time(),
        }
        clip_duration = None
        if duration:
            clip_duration = max(0, (req.end or duration) - (req.start or 0))
        return {
            "id": job,
            "title": title,
            "uploader": meta.get("uploader") or meta.get("channel"),
            "thumbnail": meta.get("thumbnail"),
            "duration": clip_duration,
            "format": req.format,
            "size_bytes": out_path.stat().st_size,
            "preview_url": f"/api/file/{job}",
            "download_url": f"/api/file/{job}?download=1",
        }
    except ExtractError as exc:
        return JSONResponse({"error": exc.message}, status_code=exc.status)


@app.get("/api/file/{file_id}")
def get_file(file_id: str, download: int = 0):
    cleanup_old()
    if not re.fullmatch(r"[0-9a-f]{32}", file_id):
        return JSONResponse({"error": "الملف غير موجود."}, status_code=404)
    info = _files.get(file_id)
    if not info or not Path(info["path"]).exists():
        return JSONResponse(
            {"error": "انتهت صلاحية الملف أو حُذف بعد التحميل. استخرج من جديد."},
            status_code=404,
        )
    ext = Path(info["path"]).suffix.lstrip(".")
    if download:
        # يُحذف الملف المؤقت بعد إتمام التحميل
        def _delete(path=info["path"], fid=file_id):
            Path(path).unlink(missing_ok=True)
            _files.pop(fid, None)

        return FileResponse(
            info["path"], media_type=MEDIA_TYPES.get(ext, "application/octet-stream"),
            filename=info["filename"], background=BackgroundTask(_delete),
        )
    return FileResponse(
        info["path"], media_type=MEDIA_TYPES.get(ext, "application/octet-stream"),
        filename=info["filename"], content_disposition_type="inline",
    )


app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
