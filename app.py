import os, re, json, time, tempfile, shutil, urllib.request, subprocess
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, FileResponse
from starlette.background import BackgroundTask
import yt_dlp

KEY = os.environ.get("API_KEY", "dev")
app = FastAPI()

DUA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
MUA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"

# preset -> yt-dlp format selector
FMTS = {
    "best": "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/bv*[height<=1080]+ba/b[height<=1080]/b",
    "720": "bv*[height<=720][ext=mp4]+ba[ext=m4a]/bv*[height<=720]+ba/b[height<=720]/b",
    "480": "bv*[height<=480][ext=mp4]+ba[ext=m4a]/b[height<=480]/b",
    "audio": "ba[ext=m4a]/ba/b",
}


def auth(key):
    if key != KEY:
        raise HTTPException(status_code=403, detail="bad key")


def http_get(url, ua=DUA, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept-Language": "en-US,en;q=0.9"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.read().decode("utf-8", "replace")


def tiktok_page(url):
    """Read the video address straight out of the TikTok post page."""
    last = None
    for ua in (MUA, DUA):
        try:
            st, html = http_get(url, ua)
        except Exception as e:
            last = "fetch: " + str(e)[:100]
            continue
        m = re.search(r'id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', html, re.S)
        if not m:
            last = "no page data (%d bytes)" % len(html)
            continue
        try:
            j = json.loads(m.group(1))
        except Exception as e:
            last = "json: " + str(e)[:80]
            continue
        sc = j.get("__DEFAULT_SCOPE__", {})
        vd = sc.get("webapp.reflow.video.detail") or sc.get("webapp.video-detail") or {}
        it = ((vd.get("itemInfo") or {}).get("itemStruct")) or {}
        v = it.get("video") or {}
        play = v.get("playAddr") or v.get("downloadAddr")
        if not play:
            last = "no play address"
            continue
        return {
            "ok": True,
            "platform": "TikTok",
            "title": (it.get("desc") or "TikTok video")[:120],
            "thumb": v.get("cover"),
            "duration": v.get("duration"),
            "formats": [{"id": "best", "label": "فيديو بدون علامة مائية · mp4", "ext": "mp4"}],
            "direct": play,
            "ua": MUA,
        }
    return {"ok": False, "error": last or "tiktok parse failed"}


def ytdlp_info(url):
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True,
            "socket_timeout": 25, "nocheckcertificate": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    if info.get("entries"):
        info = info["entries"][0]
    heights = sorted({f.get("height") for f in (info.get("formats") or [])
                      if f.get("height") and f.get("vcodec") != "none"}, reverse=True)
    fmts = []
    if heights:
        top = heights[0]
        for h, label in ((top, "أفضل جودة (%dp) · mp4" % top),
                         (min(720, top), "720p · mp4"),
                         (min(480, top), "480p · mp4")):
            if label not in [f["label"] for f in fmts]:
                key = "best" if h == top else ("720" if h == 720 else "480")
                fmts.append({"id": key, "label": label, "ext": "mp4"})
    else:
        fmts.append({"id": "best", "label": "أفضل جودة · mp4", "ext": "mp4"})
    fmts.append({"id": "audio", "label": "صوت فقط · m4a", "ext": "m4a"})
    return {
        "ok": True,
        "platform": info.get("extractor_key") or info.get("extractor") or "",
        "title": (info.get("title") or "")[:140],
        "thumb": info.get("thumbnail"),
        "duration": info.get("duration"),
        "formats": fmts,
        "direct": None,
    }


@app.get("/health")
def health():
    return {"ok": True, "ts": time.time(), "ytdlp": yt_dlp.version.__version__}


@app.get("/x")
def extract(url: str, key: str = ""):
    auth(key)
    if "tiktok.com" in url:
        r = tiktok_page(url)
        if r.get("ok"):
            return r
    try:
        return ytdlp_info(url)
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)[:280]}, status_code=422)


@app.get("/dl")
def dl(url: str, fmt: str = "best", key: str = ""):
    auth(key)
    if fmt not in FMTS:
        fmt = "best"
    tmp = tempfile.mkdtemp(prefix="vd-")
    opts = {
        "quiet": True, "no_warnings": True, "noplaylist": True, "socket_timeout": 25,
        "outtmpl": os.path.join(tmp, "%(title).80s.%(ext)s"),
        "format": FMTS[fmt], "nocheckcertificate": True,
        "retries": 2, "fragment_retries": 2, "concurrent_fragment_downloads": 4,
        "max_filesize": 300 * 1024 * 1024,
    }
    if fmt == "audio":
        opts["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "m4a"}]
    else:
        opts["merge_output_format"] = "mp4"
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            path = ydl.prepare_filename(info)
            if not os.path.exists(path):
                cands = os.listdir(tmp)
                path = os.path.join(tmp, cands[0]) if cands else path
    except Exception as e:
        shutil.rmtree(tmp, ignore_errors=True)
        raise HTTPException(status_code=422, detail=str(e)[:280])
    name = os.path.basename(path)
    return FileResponse(path, media_type="application/octet-stream", filename=name,
                        background=BackgroundTask(shutil.rmtree, tmp, True))


@app.get("/dl_direct")
def dl_direct(url: str, key: str = "", ua: str = ""):
    """Proxy a direct media address (TikTok) that refuses datacenter clients."""
    auth(key)
    import urllib.request as ur
    req = ur.Request(url, headers={"User-Agent": ua or MUA, "Referer": "https://www.tiktok.com/"})
    try:
        r = ur.urlopen(req, timeout=30)
    except Exception as e:
        raise HTTPException(status_code=502, detail=str(e)[:200])
    from fastapi.responses import StreamingResponse
    return StreamingResponse(r, media_type=r.headers.get("content-type", "video/mp4"))
