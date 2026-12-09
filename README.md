# Reel Capture

Share a TikTok or Instagram reel from your iPhone and get a finished idea note in your Obsidian vault. The service transcribes the audio and also looks at frames from the video, so on-screen text, steps and products get captured too. The note has a title, summary, takeaways, an "On screen" section, a "try this" checkbox, tags, a category and the transcript.

```
Share ▸ "Save Idea"  →  Reel Capture service  →  new note in  Vault/Ideas/
                         (yt-dlp → transcribe + frames → Claude)
```

If a video can't be downloaded (Instagram sometimes blocks this), you still get a note with the link, the caption when it's available, and anything you typed.

---

## 1. Deploy the service (Railway, about 10 minutes)

1. Put this folder in a new GitHub repo. A private repo is fine.
2. In Railway, go to **New Project**, choose **Deploy from GitHub repo** and pick the repo. Railway reads the `Dockerfile` and `railway.json` automatically.
3. Under **Variables**, add:

| Variable | Value |
|---|---|
| `CAPTURE_TOKEN` | A long random password you make up. The Shortcut sends it so no one else can use your service. |
| `ANTHROPIC_API_KEY` | Your Claude API key (console.anthropic.com) |
| `OPENAI_API_KEY` | Used only to transcribe the audio. Cost is fractions of a cent per reel. Without it the service falls back to the platform's captions, if the video has any. |
| `TIMEZONE` | `America/New_York` |
| `CATEGORIES` *(optional)* | Your own comma-separated list. The default covers OnArk, Systems That Care, Pulsily, Church & Ministry, Leadership, Book & Writing, Garden & Plants, Home, Business & Marketing, Tech & AI, Productivity and Personal. |

4. Under **Settings › Networking**, choose **Generate Domain**. Copy the URL, for example `https://reel-capture-production.up.railway.app`.
5. Open that URL in Safari. You should see the illustrated how-to page.

## 2. Build the iPhone Shortcut (about 5 minutes)

Open **Shortcuts**, tap **+** and name the shortcut **Save Idea**.

1. Tap the **ⓘ** (Details) button and turn on **Show in Share Sheet**. At the top, set it to receive **URLs** and **Text**.
   Set *If there's no input* to **Get Clipboard**. That way you can also copy a link and run the shortcut from the home screen.
2. Add **Get Contents of URL**:
   - URL: `https://YOUR-DOMAIN/capture`
   - Method: **POST**
   - Headers: `X-Capture-Token` = *your CAPTURE_TOKEN*
   - Request Body: **JSON**, with key `url` (Text) = **Shortcut Input**
3. Add **Get Dictionary Value**: get the value for key `filename` from *Contents of URL*. Then add **Set Variable** and name it `FileName`.
4. Add **Get Dictionary Value**: get the value for key `markdown` from *Contents of URL*.
5. Add **Set Name**: set the name of *Dictionary Value* to `FileName`.
6. Add **Save File**: save *Renamed Item*.
   - Turn **Ask Where to Save** off.
   - Destination: **iCloud Drive › Obsidian › (your vault)**. Subpath: `Ideas/`
   - Leave **Overwrite If File Exists** off.
7. Add **Show Notification**: `Saved 💡`

*Optional:* add **Ask for Input** ("Any thoughts?") before step 2, and add a second JSON key `note` = *Provided Input*. Your thought then appears at the top of the note. This adds a step, so leave it out if you want one-tap saving.

**Using it:** on a reel, tap **Share**. On TikTok you may need **More**, or use Copy Link and then run the shortcut. Tap **Save Idea** and wait about 10–30 seconds. The note shows up in `Ideas/`.

## 3. In Obsidian

Each note has properties (`category`, `tags`, `platform`, `status: new`). That means you can:
- browse by category with a Bases or Dataview view over the `Ideas` folder
- change `status` to `tried` or `keep` as you work through ideas
- find the transcript inside a collapsed block at the bottom of each note

## 4. Send captures to the brain

The service also keeps every capture so another program can pull them later. Captures are stored in a small SQLite file at `/data/captures.db`.

1. In Railway, open the service and go to **Settings › Volumes**. Add a volume and mount it at `/data`. Without a volume the file is lost on every redeploy. (You can use a different folder by setting `DATA_DIR`.)
2. Make sure `CAPTURE_TOKEN` is set. The list is never served without it.
3. Call `GET /captures?after=<id>&limit=<n>` with the `X-Capture-Token` header. It returns `{"captures": [...]}`, oldest first, only captures with an id above `after` (default 0). `limit` defaults to 200 and tops out at 500. Each item has `id`, `captured_at`, `url`, `platform`, `creator`, `title`, `summary`, `try_this`, `category`, `tags`, `note`, `warnings` and `markdown`. Remember the highest `id` you got and pass it as `after` next time.

`POST /capture` also returns the new `id`. If the volume is missing or not writable, the capture still works as before. The response just has `"id": null` and a "Not saved for brain" warning.

Once the brain is pulling captures, the Shortcut's **Save File** step (and the steps that build the file name) is optional. You can drop them if you no longer want notes in Obsidian.

---

## Troubleshooting

- **The note says "Couldn't fetch the video."** Instagram rate-limits cloud servers. The link is still saved. If this happens often, export your Instagram cookies to a `cookies.txt` (with a browser extension such as "Get cookies.txt LOCALLY") and paste the contents into a `YTDLP_COOKIES` variable.
- **TikTok or Instagram stops working entirely.** The platforms change often. The container runs `pip install -U yt-dlp` on every start, so redeploying in Railway usually fixes it.
- **The Shortcut times out on a long video.** Videos over 10 minutes only use the caption (`MAX_VIDEO_SECONDS`). Shorter videos should finish well under a minute.

## Run locally / test

```bash
pip install -r requirements.txt pytest
pytest -q
uvicorn app.main:app --reload
```
