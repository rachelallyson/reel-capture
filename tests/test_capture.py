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
    return {"info": FAKE_INFO, "audio_path": audio, "subtitles": "", "errors": []}


def fake_fetch_blocked(url, workdir):
    return {"info": {}, "audio_path": None, "subtitles": "",
            "errors": ["Couldn't fetch the video: login required"]}


def setup(monkeypatch, fetch, keys=True):
    monkeypatch.setattr(m, "fetch_media", fetch)
    monkeypatch.setattr(m, "CAPTURE_TOKEN", "secret")
    monkeypatch.setattr(m, "ANTHROPIC_API_KEY", "x" if keys else "")
    monkeypatch.setattr(m, "OPENAI_API_KEY", "x" if keys else "")
    monkeypatch.setattr(m, "transcribe", lambda p: "Start with radish, pea shoots and sunflower. Soak seeds overnight...")
    monkeypatch.setattr(m, "analyze", lambda meta, t, n: {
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
