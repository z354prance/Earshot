<p align="center"><img src="unraid/earshot.png" width="96" alt=""></p>

# Earshot

Record meetings and dictate notes in your browser, and get speaker-labelled transcripts back. Everything runs on your own server's CPU: no cloud services, no API keys, no GPU.

- **Meetings:** works with any meeting that runs in a browser tab (Jitsi, Google Meet, Zoom web, Teams web…). Your mic and the meeting tab are recorded as separate channels, so your own lines are always labelled correctly.
- **Dictation:** mic-only quick notes. You can add new dictations onto an existing note.
- **Upload:** transcribe an audio or video file you already have.
- **AI summaries:** each meeting gets a short recap, decisions and action items at the top, written by a small language model that runs on your server's CPU. Nothing leaves your server. Turn it off in Settings, or make one for any note from its ⋯ menu.
- **Notes library:** write your own notes, file them in nested folders, tag and pin them, and link them to one or more recordings. A note's tabs show the linked transcript and AI summary; click a timestamp chip in a note to jump to that moment, use "Cite" on a transcript line to add it to your note, and "Insert into note" or "Turn action items into checklist" to bring in a summary.
- **Transcripts:** timestamps, speaker names you can rename, inline editing, click-to-play, search across everything, and export to Markdown or text.

Speech recognition uses **NVIDIA Parakeet TDT 0.6B v2** (English) through [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx). Speaker labels use pyannote segmentation with WeSpeaker embeddings. All of it runs in one container.

## How it gets the most accurate transcripts

1. **Separate channels for meetings:** left = your microphone, right = the meeting tab. You're labelled "Me" with certainty, both sides are transcribed cleanly even when people talk over each other, and speaker detection only has to tell the *other* people apart.
2. **Echo removal:** if you use speakers instead of headphones, meeting audio leaking into your mic is detected (with automatic delay alignment) and suppressed, so it isn't transcribed twice.
3. **Speech is cut where the speaker changes**, then grouped into windows of up to 25 seconds. Longer windows give the model more context, which recovers short words that get lost in tiny clips.
4. **The fp16 model with beam-search decoding** by default, rather than the faster int8 model with greedy decoding.
5. **Optional speaker count:** enter how many people are on the call (or re-transcribe later with a count) and speaker detection doesn't have to guess.

## AI summaries

Summaries use **Qwen3.5 4B** (Apache-2.0, 4-bit) through llama.cpp, inside the same container. The 2.7 GB model file downloads into `/data/models/summary` the first time a summary is made.

- It runs after transcription, in the same queue, and never at the same time as the speech models, so peak RAM doesn't go up: about **3.5 GB** while writing a summary, freed after `UNLOAD_AFTER_MINUTES`.
- Expect roughly **1 to 2 minutes** for a short meeting on 4 cores, and longer for long ones. Meetings too long for one pass (about an hour at the default `SUMMARY_CONTEXT`) are summarized in parts, then combined.
- **Settings → AI summaries** turns automatic summaries on or off. **⋯ → Regenerate summary** remakes one, for example after you've named speakers or fixed lines. The recap is also shown in the notes list, searched, and included in `.md` and `.txt` exports.
- Dictations aren't summarized automatically; use ⋯ → Summarize on one.
- Needs an x86-64 CPU with AVX2 (most from 2013 on). On anything else the setting is disabled.
- Summaries are a convenience, and small models can miss or misread things. The transcript is the record.

## Install on Unraid

1. **Image:** every push to `main` builds `ghcr.io/z354prance/earshot:latest` with GitHub Actions. The first time it publishes, open the package on GitHub (**Packages → earshot → Package settings**) and set its visibility to **Public** so Unraid can pull it without logging in.
2. **Template:** in a terminal on Unraid:
   ```sh
   wget -O /boot/config/plugins/dockerMan/templates-user/my-earshot.xml \
     https://raw.githubusercontent.com/z354prance/Earshot/main/unraid/earshot.xml
   ```
   Then go to **Docker → Add Container**, pick **earshot** from the template list, check the settings and click **Apply**.
3. **First start** downloads about 1.2 GB of models into `/mnt/user/appdata/earshot/models`. The sidebar says "Downloading models" until that's done.
4. **Create your login:** open the container's log (**Docker → Earshot icon → Logs**) and copy the setup code it prints. Open Earshot, enter the code, and choose a username and password.
5. **HTTPS (required for recording):** browsers only allow mic and tab capture on secure pages. In **Zoraxy**, add a proxy rule from your HTTPS hostname to `http://<unraid-ip>:8765`, then always open Earshot through that hostname.

## Login and security

Earshot is built to sit on the internet behind your reverse proxy:

- **Single-user login** on by default. Passwords are stored as scrypt hashes, never in plain text.
- **First-run setup needs a one-time code from the container log**, so nobody else can claim the account before you do, even if the site is already public.
- **Sessions** use random tokens in HttpOnly, SameSite cookies, marked Secure over HTTPS. "Keep me signed in" lasts 30 days from last use; otherwise 12 hours.
- **Brute-force lockout:** 5 wrong attempts from one IP locks that IP out for 15 minutes. The real visitor IP is only taken from `X-Forwarded-For` when the request comes from a trusted proxy network (`FORWARDED_ALLOW_IPS`, private networks by default), so it can't be spoofed from outside.
- **CSRF protection:** every change needs a custom request header that other sites can't send, on top of SameSite cookies.
- **Settings → Account:** change your password (this signs out every other device) or sign out other devices.

**Forgot your password?** In the Unraid terminal:

```sh
docker exec -it -u 99:100 Earshot python -m app.passwd
```

**Using SSO on the proxy** (Authelia, Authentik, Zoraxy SSO)? Set `AUTH_DISABLED=true` to skip Earshot's own login. Only do this when the proxy really enforces a login. Otherwise anyone could reach your recordings.

### Building on Unraid instead of pulling

```sh
docker build -t earshot:latest https://github.com/z354prance/Earshot.git
```
Then set **Repository** in the template to `earshot:latest`. Unraid will show "not available" for updates on a locally built image. That's expected.

## Settings (container variables)

| Variable | Default | What it does |
|---|---|---|
| `MODEL_PRECISION` | `fp16` | `fp16` is most accurate. `int8` is ~30% faster and very slightly less accurate. |
| `DECODING` | `modified_beam_search` | `greedy_search` is a little faster. |
| `THREADS` | half your cores | CPU threads used for transcription. |
| `DIARIZATION_THRESHOLD` | `0.5` | Used when the number of speakers isn't given. Lower finds more speakers, higher merges similar voices. |
| `KEEP_AUDIO_HOURS` | `24` | Audio is deleted this many hours after its transcription finishes. Only the transcript is kept. |
| `AUTH_DISABLED` | `false` | Turn off Earshot's login. Only when an SSO proxy already requires a login. |
| `FORWARDED_ALLOW_IPS` | private networks | Proxies trusted to pass the real visitor IP (used for lockouts). |
| `SUMMARIES` | `true` | Starting value of the Settings toggle for automatic meeting summaries. Changing the toggle in the app overrides it. |
| `SUMMARY_CONTEXT` | `16384` | Tokens the summary model reads at once. Higher handles longer meetings in one pass but uses more RAM. |
| `SUMMARY_MODEL_URL` | Qwen3.5 4B Q4_K_M | Any chat-capable GGUF file URL, if you want a different model. |
| `UNLOAD_AFTER_MINUTES` | `5` | Free the models' RAM after this many idle minutes. |
| `TZ` | `America/Chicago` | Used for note titles and exports. |
| `PUID` / `PGID` | `99` / `100` | Owner of the files in app data. |

## Speed

Transcription runs after you press Stop, one recording at a time, in a queue. On CPU, expect roughly **a third to a half of the meeting's length** with the default settings on a modern 8-core server, and less with `MODEL_PRECISION=int8` or `DECODING=greedy_search`. Short dictations are usually ready in a few seconds.

**RAM:** summaries peak at about 3.5 GB (see above). While transcribing, the fp16 model uses about **4–5 GB** (the CPU expands it to full precision in memory). `int8` uses about **1–2 GB**. The models are unloaded after 5 idle minutes (`UNLOAD_AFTER_MINUTES`), so Earshot sits at well under 200 MB between jobs.

## Tips for best results

- **Wear headphones on calls.** Your mic then only hears you, which is the cleanest possible input.
- In the share picker, choose the meeting **tab** (not a window or the whole screen), and keep **"Also share tab audio"** on.
- Enter the number of people on the call when you know it.
- If speaker labels come out wrong, use **⋯ → Transcribe again with a speaker count**.
- Keep the Earshot tab open while recording. Audio uploads to the server every 10 seconds, so if the tab closes or crashes, everything up to that point is kept and transcribed automatically.

## Data

Everything lives in `/data` (your app data share):

```
/data/earshot.db     recordings, transcripts, notes, folders, tags (SQLite)
/data/audio/<id>/    recorded audio (Opus), deleted 24 h after transcription
/data/models/        speech models and the summary model
```

## Development

```sh
pip install -r requirements.txt
DATA_DIR=./data python -m uvicorn app.main:app --reload --port 8765
```
Then open http://localhost:8765 (`localhost` counts as secure, so recording works without HTTPS).

## Credits

Speech models by NVIDIA (Parakeet, CC-BY-4.0), pyannote (MIT), WeSpeaker (Apache-2.0) and Silero VAD (MIT), packaged by the sherpa-onnx project (Apache-2.0). Inter and JetBrains Mono fonts under the SIL Open Font License.
