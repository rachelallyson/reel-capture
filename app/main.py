"""Reel Capture: turn a shared TikTok / Instagram link into an Obsidian idea note.

Flow: iPhone Shortcut (share sheet) -> POST /capture {url} -> this service
  1. pulls caption, creator, title and (if possible) audio with yt-dlp
  2. transcribes the audio (OpenAI) or falls back to platform subtitles
  3. asks Claude for a title, summary, key takeaways, category and tags
  4. returns {filename, markdown} which the Shortcut saves into the vault.

If any step fails the service still returns a usable note with the link,
so nothing you share is ever lost. Each capture is also kept in a SQLite file
under DATA_DIR, and GET /captures (token required) lets the brain pull them.
"""

from __future__ import annotations

import hmac
import json
import os
import re
import sqlite3
import tempfile
import unicodedata
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel

# ---------------------------------------------------------------- settings

CAPTURE_TOKEN = os.getenv("CAPTURE_TOKEN", "")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY") or os.getenv("CLAUDE_KEY", "")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5")
TRANSCRIBE_MODEL = os.getenv("TRANSCRIBE_MODEL", "gpt-4o-transcribe")
MAX_FRAMES = int(os.getenv("MAX_FRAMES", "10"))
TIMEZONE = os.getenv("TIMEZONE", "America/New_York")
DATA_DIR = os.getenv("DATA_DIR", "/data")
MAX_VIDEO_SECONDS = int(os.getenv("MAX_VIDEO_SECONDS", "600"))
CATEGORIES = [
    c.strip()
    for c in os.getenv(
        "CATEGORIES",
        "OnArk, Systems That Care, Pulsily, Church & Ministry, Leadership, "
        "Book & Writing, Garden & Plants, Home, Business & Marketing, "
        "Tech & AI, Productivity, Personal",
    ).split(",")
    if c.strip()
]
# Optional: Instagram often needs a logged-in session. Paste a Netscape
# cookies.txt into this env var if Instagram audio keeps failing.
COOKIES_TXT = os.getenv("YTDLP_COOKIES", "")

app = FastAPI(title="Reel Capture")


@app.on_event("startup")
def _warm_whisper() -> None:
    """Load the local Whisper model in the background so the first share isn't slow."""
    if not OPENAI_API_KEY:
        import threading

        threading.Thread(target=local_model, daemon=True).start()


class CaptureRequest(BaseModel):
    url: str
    note: str | None = None  # optional thought typed in the share sheet


# ---------------------------------------------------------------- helpers

URL_RE = re.compile(r"https?://\S+")


def extract_url(raw: str) -> str:
    """Share sheets sometimes send 'Check this out! https://...' - pull the link."""
    m = URL_RE.search(raw or "")
    if not m:
        raise HTTPException(400, "No link found in what was shared.")
    return m.group(0).rstrip(").,]>\"'")


def detect_platform(url: str) -> str:
    u = url.lower()
    if "tiktok.com" in u:
        return "TikTok"
    if "instagram.com" in u or "instagr.am" in u:
        return "Instagram"
    if "youtube.com" in u or "youtu.be" in u:
        return "YouTube"
    if "facebook.com" in u or "fb.watch" in u:
        return "Facebook"
    return "Web"


def safe_filename(title: str, when: datetime) -> str:
    """Letters, digits, spaces, . _ - only, so iCloud/Obsidian never choke."""
    t = unicodedata.normalize("NFKC", title or "Idea")
    t = re.sub(r"[^\w\s.\-]", "", t, flags=re.UNICODE)
    t = re.sub(r"\s+", " ", t).strip()[:70].strip(" .-") or "Idea"
    return f"{when:%Y-%m-%d} {t}.md"


def yaml_str(s: str) -> str:
    return json.dumps(s or "", ensure_ascii=False)


def tag_slug(s: str) -> str:
    s = re.sub(r"[^\w\s\-/]", "", s.lower(), flags=re.UNICODE)
    return re.sub(r"[\s_]+", "-", s).strip("-")


# ---------------------------------------------------------------- fetching


def fetch_media(url: str, workdir: Path) -> dict:
    """Get metadata, audio, frames and subtitles (best effort). Never raises."""
    import yt_dlp

    out: dict = {"info": {}, "audio_path": None, "frames": [], "subtitles": "", "errors": []}
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "outtmpl": str(workdir / "media.%(ext)s"),
        # small video is plenty for reading on-screen text, keeps it fast
        "format": "best[height<=720][vcodec!=none][acodec!=none]/bv*[height<=720]+ba/best",
        "merge_output_format": "mp4",
        "writesubtitles": True,
        "writeautomaticsub": True,
        "subtitleslangs": ["en.*", "eng.*", "en"],
        "subtitlesformat": "vtt/srt/best",
        "writethumbnail": True,
        "socket_timeout": 20,
    }
    if COOKIES_TXT:
        cookie_file = workdir / "cookies.txt"
        cookie_file.write_text(COOKIES_TXT)
        opts["cookiefile"] = str(cookie_file)

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            out["info"] = info or {}
            duration = (info or {}).get("duration") or 0
            if duration and duration > MAX_VIDEO_SECONDS:
                out["errors"].append(f"Video is {int(duration)}s long; only the caption was used.")
            else:
                ydl.download([url])
    except Exception as e:  # noqa: BLE001 - we want a note no matter what
        out["errors"].append(f"Couldn't fetch the video: {str(e)[:200]}")

    videos = [p for p in workdir.glob("media*") if p.suffix.lower() in (".mp4", ".mov", ".webm", ".mkv", ".m4v")]
    if videos:
        video = videos[0]
        out["audio_path"] = extract_audio(video, workdir)
        out["frames"] = extract_frames(video, workdir, out["info"].get("duration") or 0)
    if not out["frames"]:
        # photo posts / carousels: use whatever images came down
        imgs = [p for p in workdir.glob("media*") if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")]
        out["frames"] = [shrink_image(p, workdir) for p in imgs[:MAX_FRAMES]]
        out["frames"] = [f for f in out["frames"] if f]
    if not out["info"]:
        out["info"] = oembed(url)
        thumb = out["info"].pop("_thumbnail", None)
        if thumb and not out["frames"]:
            img = download_image(thumb, workdir)
            if img:
                out["frames"] = [img]
    subs = sorted(workdir.glob("media*.vtt")) + sorted(workdir.glob("media*.srt"))
    if subs:
        out["subtitles"] = clean_subtitles(subs[0].read_text(errors="ignore"))
    return out


def oembed(url: str) -> dict:
    """Official public embed info (caption, creator, cover image). Used when
    the video itself can't be downloaded."""
    endpoints = {
        "TikTok": "https://www.tiktok.com/oembed",
        "YouTube": "https://www.youtube.com/oembed",
    }
    ep = endpoints.get(detect_platform(url))
    if not ep:
        return {}
    try:
        r = httpx.get(ep, params={"url": url, "format": "json"}, timeout=15, follow_redirects=True)
        r.raise_for_status()
        d = r.json()
        return {"title": "", "description": d.get("title", ""),
                "uploader": d.get("author_unique_id") or d.get("author_name", ""),
                "_thumbnail": d.get("thumbnail_url")}
    except Exception:  # noqa: BLE001
        return {}


def download_image(src: str, workdir: Path) -> Path | None:
    try:
        r = httpx.get(src, timeout=20, follow_redirects=True)
        r.raise_for_status()
        raw = workdir / "cover_raw"
        raw.write_bytes(r.content)
        return shrink_image(raw, workdir)
    except Exception:  # noqa: BLE001
        return None


def run_ffmpeg(args: list[str]) -> bool:
    import subprocess

    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args],
                       capture_output=True, timeout=120)
    return r.returncode == 0


def extract_audio(video: Path, workdir: Path) -> Path | None:
    out = workdir / "audio.mp3"
    # mono, 16 kHz, light loudness normalising: what speech models like best
    ok = run_ffmpeg(["-i", str(video), "-vn", "-ac", "1", "-ar", "16000",
                     "-af", "loudnorm", "-b:a", "48k", str(out)])
    return out if ok and out.exists() and out.stat().st_size > 2000 else None


def extract_frames(video: Path, workdir: Path, duration: float) -> list[Path]:
    """One pass, in time order: the first frame, every scene change (new text
    overlay, new step) and at least one frame every few seconds. Then spread
    down to MAX_FRAMES, 768px wide."""
    fdir = workdir / "frames"
    fdir.mkdir(exist_ok=True)
    gap = max(1.5, (duration or 30) / MAX_FRAMES)
    select = (f"select='isnan(prev_selected_t)+gt(scene\\,0.22)"
              f"+gte(t-prev_selected_t\\,{gap:.2f})',scale=768:-2")
    run_ffmpeg(["-i", str(video), "-vf", select, "-vsync", "vfr",
                "-q:v", "4", "-frames:v", "120", str(fdir / "f_%04d.jpg")])
    frames = sorted(fdir.glob("f_*.jpg"))
    if len(frames) > MAX_FRAMES:  # spread the picks across the video
        step = len(frames) / MAX_FRAMES
        frames = [frames[int(i * step)] for i in range(MAX_FRAMES)]
    return frames


def shrink_image(img: Path, workdir: Path) -> Path | None:
    out = workdir / f"img_{img.stem}.jpg"
    return out if run_ffmpeg(["-i", str(img), "-vf", "scale='min(768,iw)':-2", str(out)]) else None


def clean_subtitles(text: str) -> str:
    lines, last = [], None
    for line in text.splitlines():
        line = line.strip()
        if (
            not line
            or line.startswith(("WEBVTT", "Kind:", "Language:", "NOTE"))
            or "-->" in line
            or line.isdigit()
        ):
            continue
        line = re.sub(r"<[^>]+>", "", line)
        if line and line != last:
            lines.append(line)
            last = line
    return " ".join(lines)


LOCAL_WHISPER_MODEL = os.getenv("LOCAL_WHISPER_MODEL", "small")
_local_model = None


def local_model():
    global _local_model
    if _local_model is None:
        from faster_whisper import WhisperModel

        _local_model = WhisperModel(LOCAL_WHISPER_MODEL, device="cpu", compute_type="int8")
    return _local_model


def transcribe_local(audio_path: Path, context: str = "") -> str:
    """Free, on-server Whisper. Used when there's no OpenAI key."""
    import subprocess

    import numpy as np

    # decode with ffmpeg ourselves (avoids PyAV version mismatches)
    raw = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-i", str(audio_path), "-f", "f32le",
         "-ac", "1", "-ar", "16000", "-"], capture_output=True, timeout=120, check=True,
    ).stdout
    audio = np.frombuffer(raw, dtype=np.float32)
    segments, _ = local_model().transcribe(
        audio, beam_size=5, vad_filter=True,
        initial_prompt=context[:500] or None,
    )
    return " ".join(s.text.strip() for s in segments).strip()


def transcribe(audio_path: Path, context: str = "") -> str:
    """OpenAI transcription if a key is set, otherwise local Whisper. The
    caption is passed as a hint so names, brands and jargon come out right."""
    if not audio_path:
        return ""
    if not OPENAI_API_KEY:
        return transcribe_local(audio_path, context)
    last_err = None
    for model in dict.fromkeys([TRANSCRIBE_MODEL, "whisper-1"]):
        try:
            with open(audio_path, "rb") as f:
                r = httpx.post(
                    "https://api.openai.com/v1/audio/transcriptions",
                    headers={"Authorization": f"Bearer {OPENAI_API_KEY}"},
                    data={"model": model, "response_format": "text",
                          "prompt": context[:800]},
                    files={"file": (audio_path.name, f, "audio/mpeg")},
                    timeout=120,
                )
            r.raise_for_status()
            return r.text.strip()
        except Exception as e:  # noqa: BLE001
            last_err = e
    raise RuntimeError(str(last_err))


# ---------------------------------------------------------------- Claude

IDEA_TOOL = {
    "name": "save_idea",
    "description": "Save the structured idea extracted from a short social video.",
    "input_schema": {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Short, specific note title (max ~8 words). Name the idea, not the video."},
            "summary": {"type": "string", "description": "1-2 sentences: what the idea is and why it's useful."},
            "takeaways": {"type": "array", "items": {"type": "string"}, "description": "2-6 concrete, actionable takeaways, steps, or specifics (names of tools, products, numbers) mentioned."},
            "try_this": {"type": "string", "description": "One concrete next action Rachel could take to use this idea. Empty if none fits."},
            "category": {"type": "string", "description": "Best-fitting category from the provided list."},
            "tags": {"type": "array", "items": {"type": "string"}, "description": "3-6 short lowercase topic tags."},
            "resources": {"type": "array", "items": {"type": "string"}, "description": "Tools, apps, books, products or websites named or shown in the video."},
            "on_screen": {"type": "array", "items": {"type": "string"}, "description": "What the frames show that the audio doesn't: on-screen text overlays (quote them), steps demonstrated, settings/menus, ingredients, layouts, products. Empty if the frames add nothing."},
        },
        "required": ["title", "summary", "takeaways", "category", "tags"],
    },
}

SYSTEM = (
    "You turn short social videos into idea notes for Rachel, a church-tech founder "
    "(OnArk, a Planning Center church check-in SaaS), systems consultant (Systems That Care), "
    "app builder, writer, and gardener. Capture the useful idea faithfully - don't invent "
    "details that aren't in the material. If the material is thin (no transcript), say what "
    "you can from the caption and keep takeaways honest and short. You'll often get frames "
    "from the video in order: read any on-screen text carefully (many reels put the real "
    "content in text overlays with music instead of speech) and use what's shown to fill in "
    "steps, names and specifics the transcript misses."
)


def analyze(meta: dict, transcript: str, user_note: str | None, frames: list[Path] | None = None) -> dict:
    material = {
        "platform": meta.get("platform"),
        "creator": meta.get("creator"),
        "video_title": meta.get("title"),
        "caption": meta.get("description"),
        "hashtags": meta.get("hashtags"),
        "transcript": transcript[:15000],
        "rachels_note": user_note or "",
    }
    from anthropic import Anthropic

    import base64

    content: list = []
    for i, fr in enumerate(frames or []):
        content.append({"type": "text", "text": f"Frame {i + 1}:"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                        "data": base64.b64encode(fr.read_bytes()).decode()}})
    content.append({"type": "text", "text": (
        "Write up this video by calling the save_idea tool.\n\n"
        f"Categories to choose from: {', '.join(CATEGORIES)}\n\n"
        f"Material:\n{json.dumps(material, ensure_ascii=False, indent=2)}")})

    client = Anthropic(api_key=ANTHROPIC_API_KEY)
    msg = client.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=2000,
        system=SYSTEM,
        tools=[IDEA_TOOL],
        tool_choice={"type": "auto"},
        messages=[{"role": "user", "content": content}],
    )
    for block in msg.content:
        if block.type == "tool_use":
            return dict(block.input)
    # fallback: model answered in text; pull out a JSON object if there is one
    text = "".join(getattr(b, "text", "") for b in msg.content)
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        try:
            d = json.loads(m.group(0))
            if d.get("title"):
                return d
        except ValueError:
            pass
    raise RuntimeError("Claude returned no idea.")


def fallback_idea(meta: dict) -> dict:
    caption = (meta.get("description") or "").strip()
    first_line = caption.splitlines()[0] if caption else ""
    title = meta.get("title") or first_line[:60] or f"{meta.get('platform')} idea"
    return {
        "title": title,
        "summary": caption[:400] or "Saved link - open it to rewatch.",
        "takeaways": [],
        "try_this": "",
        "category": "Inbox",
        "tags": [],
        "resources": [],
    }


# ---------------------------------------------------------------- note


def build_note(url: str, meta: dict, idea: dict, transcript: str, user_note: str | None,
               when: datetime, problems: list[str]) -> str:
    tags = ["idea", tag_slug(meta["platform"])] + [tag_slug(t) for t in idea.get("tags", [])]
    tags = list(dict.fromkeys(t for t in tags if t))
    fm = [
        "---",
        f"title: {yaml_str(idea['title'])}",
        f"source: {yaml_str(url)}",
        f"platform: {meta['platform']}",
        f"creator: {yaml_str(meta.get('creator') or '')}",
        f"category: {yaml_str(idea.get('category') or 'Inbox')}",
        "tags: [" + ", ".join(tags) + "]",
        f"captured: {when:%Y-%m-%d %H:%M}",
        "status: new",
        "---",
        "",
    ]
    body = [f"# {idea['title']}", ""]
    body.append(f"[Watch on {meta['platform']}]({url})" + (f" · {meta['creator']}" if meta.get("creator") else ""))
    body.append("")
    if user_note:
        body += ["> [!note] My note", f"> {user_note.strip()}", ""]
    body += ["## The idea", idea.get("summary", "").strip(), ""]
    if idea.get("takeaways"):
        body += ["## Takeaways"] + [f"- {t}" for t in idea["takeaways"]] + [""]
    if idea.get("try_this"):
        body += ["## Try this", f"- [ ] {idea['try_this']}", ""]
    if idea.get("on_screen"):
        body += ["## On screen"] + [f"- {t}" for t in idea["on_screen"]] + [""]
    if idea.get("resources"):
        body += ["## Mentioned"] + [f"- {r}" for r in idea["resources"]] + [""]
    if meta.get("description"):
        body += ["## Original caption", "```", meta["description"].strip()[:2000], "```", ""]
    if transcript:
        body += ["> [!quote]- Transcript"] + [f"> {ln}" for ln in transcript.strip().splitlines()] + [""]
    if problems:
        body += ["> [!warning] Capture notes"] + [f"> - {p}" for p in problems] + [""]
    return "\n".join(fm + body)


# ---------------------------------------------------------------- routes


def check_token(token: str | None) -> None:
    if CAPTURE_TOKEN and token != CAPTURE_TOKEN:
        raise HTTPException(401, "Wrong or missing capture token.")


def db() -> sqlite3.Connection:
    """Open (creating dir and table on first use) the captures database."""
    Path(DATA_DIR).mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(Path(DATA_DIR) / "captures.db")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS captures ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, captured_at TEXT, payload TEXT)"
    )
    return conn


GUIDE = Path(__file__).parent / "static" / "index.html"


@app.get("/", response_class=HTMLResponse)
def guide() -> str:
    return GUIDE.read_text()


@app.get("/health", response_class=PlainTextResponse)
def health() -> str:
    return "Reel Capture is running."


@app.post("/capture")
def capture(req: CaptureRequest, x_capture_token: str | None = Header(default=None)):
    check_token(x_capture_token)
    url = extract_url(req.url)
    when = datetime.now(ZoneInfo(TIMEZONE))
    problems: list[str] = []

    with tempfile.TemporaryDirectory() as tmp:
        fetched = fetch_media(url, Path(tmp))
        problems += fetched["errors"]
        info = fetched["info"]
        meta = {
            "platform": detect_platform(url),
            "creator": info.get("uploader") or info.get("creator") or info.get("channel") or "",
            "title": (info.get("title") or "").strip(),
            "description": (info.get("description") or "").strip(),
            "hashtags": info.get("tags") or [],
        }

        transcript = ""
        if fetched["audio_path"]:
            try:
                hint = " ".join([meta["title"], meta["description"], " ".join(meta["hashtags"])])
                transcript = transcribe(fetched["audio_path"], hint)
            except Exception as e:  # noqa: BLE001
                problems.append(f"Transcription failed: {str(e)[:150]}")
        if not transcript and fetched["subtitles"]:
            transcript = fetched["subtitles"]

        idea = None
        if ANTHROPIC_API_KEY:
            try:
                idea = analyze(meta, transcript, req.note, fetched["frames"])
            except Exception as e:  # noqa: BLE001
                problems.append(f"Summary failed: {str(e)[:150]}")
        else:
            problems.append("No ANTHROPIC_API_KEY set, so no AI summary.")

    if not idea:
        idea = fallback_idea(meta)
        # generic fallback titles would collide; add the time
        idea["title"] = f"{idea['title']} {when:%H%M}"

    markdown = build_note(url, meta, idea, transcript, req.note, when, problems)
    payload = {
        "url": url,
        "platform": meta["platform"],
        "creator": meta["creator"],
        "title": idea["title"],
        "summary": idea.get("summary", ""),
        "try_this": idea.get("try_this", ""),
        "category": idea.get("category", "Inbox"),
        "tags": list(idea.get("tags", [])),
        "note": req.note or "",
        "warnings": list(problems),
        "markdown": markdown,
    }
    capture_id = None
    try:
        conn = db()
        try:
            with conn:
                capture_id = conn.execute(
                    "INSERT INTO captures (captured_at, payload) VALUES (?, ?)",
                    (when.isoformat(timespec="seconds"), json.dumps(payload)),
                ).lastrowid
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001 - sharing must never fail on storage
        problems.append(f"Not saved for brain: {str(e)[:150]}")
    return JSONResponse(
        {
            "id": capture_id,
            "filename": safe_filename(idea["title"], when),
            "title": idea["title"],
            "category": idea.get("category", "Inbox"),
            "markdown": markdown,
            "warnings": problems,
        }
    )


@app.get("/captures")
def list_captures(
    after: int = 0,
    limit: int = 200,
    x_capture_token: str | None = Header(default=None),
):
    if not CAPTURE_TOKEN:
        raise HTTPException(503, "Set CAPTURE_TOKEN to enable listing.")
    if not hmac.compare_digest((x_capture_token or "").encode(), CAPTURE_TOKEN.encode()):
        raise HTTPException(401, "Wrong or missing capture token.")
    limit = max(1, min(limit, 500))
    conn = db()
    try:
        rows = conn.execute(
            "SELECT id, captured_at, payload FROM captures WHERE id > ? ORDER BY id LIMIT ?",
            (after, limit),
        ).fetchall()
    finally:
        conn.close()
    return {"captures": [{"id": i, "captured_at": at, **json.loads(p)} for i, at, p in rows]}
