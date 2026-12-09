from pathlib import Path

from fastapi.testclient import TestClient

import app.main as m

client = TestClient(m.app)

FAKE_INFO = {
    "uploader": "plantmom.daily",
    "title": "",
    "description": "3 microgreens you can grow on your counter 🌱 #microgreens #indoorgarden",
    "tags": ["microgreens", "indoorgarden"],
    "duration": 42,
}


def fake_fetch_ok(url, workdir: Path):
    audio = workdir / "media.mp3"
    audio.write_bytes(b"fake")
    return {"info": FAKE_INFO, "audio_path": audio, "frames": [], "subtitles": "", "errors": []}


def fake_fetch_blocked(url, workdir):
    return {"info": {}, "audio_path": None, "frames": [], "subtitles": "",
            "errors": ["Couldn't fetch the video: login required"]}


def setup(monkeypatch, fetch, keys=True):
    monkeypatch.setattr(m, "fetch_media", fetch)
    monkeypatch.setattr(m, "CAPTURE_TOKEN", "secret")
    monkeypatch.setattr(m, "ANTHROPIC_API_KEY", "x" if keys else "")
    monkeypatch.setattr(m, "OPENAI_API_KEY", "x" if keys else "")
    monkeypatch.setattr(m, "transcribe", lambda p, c="": "Start with radish, pea shoots and sunflower. Soak seeds overnight...")
    monkeypatch.setattr(m, "analyze", lambda meta, t, n, f=None: {
        "title": "Countertop microgreens: radish, pea & sunflower",
        "summary": "Three fast microgreens that grow indoors with no grow light.",
        "takeaways": ["Soak seeds overnight", "Harvest in 7-10 days"],
        "try_this": "Order radish seeds and start one tray this week",
        "category": "Garden & Plants",
        "tags": ["microgreens", "indoor garden"],
        "resources": ["True Leaf Market"],
    })


def test_full_capture(monkeypatch):
    setup(monkeypatch, fake_fetch_ok)
    r = client.post("/capture", headers={"X-Capture-Token": "secret"},
                    json={"url": "Look at this! https://www.tiktok.com/@plantmom.daily/video/123?is_from_webapp=1 "})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["filename"].endswith(" Countertop microgreens radish pea  sunflower.md") or d["filename"].endswith(".md")
    assert "&" not in d["filename"] and ":" not in d["filename"]
    md = d["markdown"]
    assert "platform: TikTok" in md
    assert "tags: [idea, tiktok, microgreens, indoor-garden]" in md
    assert "- [ ] Order radish seeds" in md
    assert "> [!quote]- Transcript" in md
    assert d["warnings"] == []
    print("\n" + d["filename"] + "\n" + md)


def test_blocked_video_still_saves_link(monkeypatch):
    setup(monkeypatch, fake_fetch_blocked, keys=False)
    r = client.post("/capture", headers={"X-Capture-Token": "secret"},
                    json={"url": "https://www.instagram.com/reel/ABC123/", "note": "for OnArk onboarding"})
    assert r.status_code == 200
    md = r.json()["markdown"]
    assert "https://www.instagram.com/reel/ABC123/" in md
    assert "for OnArk onboarding" in md
    assert "login required" in md
    print("\n" + r.json()["filename"] + "\n" + md)


def test_wrong_token(monkeypatch):
    setup(monkeypatch, fake_fetch_ok)
    r = client.post("/capture", headers={"X-Capture-Token": "nope"}, json={"url": "https://tiktok.com/x"})
    assert r.status_code == 401


def test_no_link(monkeypatch):
    setup(monkeypatch, fake_fetch_ok)
    r = client.post("/capture", headers={"X-Capture-Token": "secret"}, json={"url": "just text"})
    assert r.status_code == 400


def test_subtitle_cleaning():
    vtt = "WEBVTT\n\n00:00.000 --> 00:02.000\nHello <c>there</c>\n\n00:02.000 --> 00:04.000\nHello there\nfriends\n"
    assert m.clean_subtitles(vtt) == "Hello there friends"


def test_real_ffmpeg_frames_and_audio(tmp_path):
    """Build a 20s video with 4 colour 'slides' + a tone, check extraction."""
    import subprocess
    vid = tmp_path / "media.mp4"
    subprocess.run([
        "ffmpeg", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "color=red:s=720x1280:d=5",
        "-f", "lavfi", "-i", "color=green:s=720x1280:d=5",
        "-f", "lavfi", "-i", "color=blue:s=720x1280:d=5",
        "-f", "lavfi", "-i", "color=white:s=720x1280:d=5",
        "-f", "lavfi", "-i", "sine=frequency=300:duration=20",
        "-filter_complex", "[0][1][2][3]concat=n=4:v=1:a=0[v]",
        "-map", "[v]", "-map", "4", "-shortest", str(vid)], check=True)
    frames = m.extract_frames(vid, tmp_path, 20)
    assert 4 <= len(frames) <= m.MAX_FRAMES
    assert all(f.stat().st_size > 0 for f in frames)
    assert frames == sorted(frames)
    audio = m.extract_audio(vid, tmp_path)
    assert audio and audio.exists()


def test_analyze_sends_frames_to_claude(monkeypatch, tmp_path):
    import anthropic
    from types import SimpleNamespace
    sent = {}

    class FakeMessages:
        def create(self, **kw):
            sent.update(kw)
            return SimpleNamespace(content=[SimpleNamespace(type="tool_use", input={
                "title": "T", "summary": "S", "takeaways": [], "category": "Home", "tags": [],
                "on_screen": ["Text overlay: 'Step 1'"]})])

    monkeypatch.setattr(anthropic, "Anthropic", lambda api_key: SimpleNamespace(messages=FakeMessages()))
    fr = tmp_path / "f.jpg"
    fr.write_bytes(b"\xff\xd8jpeg")
    idea = m.analyze({"platform": "TikTok"}, "hi", None, [fr, fr])
    blocks = sent["messages"][0]["content"]
    assert [b["type"] for b in blocks].count("image") == 2
    assert blocks[-1]["type"] == "text" and "Categories" in blocks[-1]["text"]
    assert idea["on_screen"] == ["Text overlay: 'Step 1'"]


def test_guide_page():
    r = client.get("/")
    assert r.status_code == 200 and "Save Idea" in r.text
    assert client.get("/health").text == "Reel Capture is running."
