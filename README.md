# 🎙️ → 📄 plaudautomation

> **Turns your Plaud voice recordings into clean, Circleback-style meeting notes — automatically, and privately, on your own Mac.**

Clone it, run `./run`, follow a short setup wizard, and a recording you make on a Plaud device turns into a tidy note — title, summary, action items, named speakers, and the audio you can play back — **without you lifting a finger**. Notes can land in **Notion** or in a **local notes app** on `localhost`. Everything heavy (transcription, speaker recognition) runs **on your Mac** by default; the only thing that ever leaves is the transcript text sent to the AI you choose for summaries. If you'd rather keep the Mac free, transcription can run on **DeepInfra** instead (about 3¢ per hour of audio).

![local-first](https://img.shields.io/badge/local--first-✅-2ea44f)
![runs on](https://img.shields.io/badge/runs%20on-Apple%20Silicon-555)
![setup](https://img.shields.io/badge/setup-clone%20%26%20./run-blue)
![destinations](https://img.shields.io/badge/notes%20to-Notion%20or%20Local-8a3915)
![summaries](https://img.shields.io/badge/summaries-OpenAI%20or%20Claude-8a3915)
![schedule](https://img.shields.io/badge/automation-every%2030%20min-blue)

> Apple-Silicon Macs, Python 3.12. The web app binds to `127.0.0.1` only.

---

## ⚡ At a glance

| | |
|---|---|
| 🏠 **Runs on** | Your Mac (Apple Silicon) — no server, no cloud worker |
| 🚀 **Setup** | `git clone` → `./run` → a browser **setup wizard** installs the pipeline and saves your choices |
| 📤 **Notes go to** | **Notion** *or* a **local notes app** (your choice in the wizard) |
| 🤖 **Summaries by** | **OpenAI** *or* **Claude** — your key, your model (cost shown up front) |
| 🗣️ **Transcription** | **Local** Whisper (MLX `large-v3`) — **free**, audio never sent to transcribe · *or* the same model on **DeepInfra** (~3¢ / hour of audio) if you'd rather not tie up the Mac |
| 👥 **Speaker names** | **Local** voiceprint library (cosine ≥ 0.75); name voices right in the app |
| 🖥️ **The app** | A local web dashboard to browse notes, play audio, and name speakers |
| ⏰ **Schedule** | Every **30 minutes**, plus on login / wake (a `launchd` agent) |
| 🔒 **Privacy** | Audio + voiceprints stay local; only *transcript → your AI* (plus *audio → Notion* and *audio → DeepInfra*, if you pick them) ever leave |

---

## 🚀 Quick start

```bash
git clone https://github.com/bestankit-sudo/plaud-notion-automation.git
cd plaud-notion-automation
./run
```

`./run` checks you're on an Apple-Silicon Mac, sets up a virtualenv, and opens a **setup wizard** in your browser. The wizard has two steps:

1. **Set up your Mac** — installs the local pipeline (Homebrew, ffmpeg, Python 3.12, Node.js, the on-device ML stack, a one-click Plaud login, and the background agents). Each step says *why it's needed* and *how*, and skips anything you already have.
2. **Configure** — pick where notes go (**Local** or **Notion**), which **AI** writes the summaries (**OpenAI** or **Claude**, with a cost estimate), where transcription runs (**this Mac**, free, or **DeepInfra**), and paste your keys. "Test" buttons check each one.

Click **Finish**, and the same URL becomes your **notes dashboard**. From then on it runs itself: every ~30 minutes the worker checks Plaud for new recordings and turns them into notes.

> The setup steps install real software on your Mac (Homebrew packages, a Python ML environment, background agents). The wizard streams each install's live log so you can see exactly what runs.

---

## 🖥️ The app

Once configured, `./run` (or the always-on background agent) serves a small local web app at **`http://127.0.0.1:8787`**:

- **Notes list + detail** — every meeting as a clean page: overview, topic sections, action items, attendees, the full transcript, and the **audio you can play back**.
- **Speaker Key** — the part that makes notes *yours*. For each voice in a meeting you can press ▶ to hear a snippet, type a name, and **Save**. Naming a voice **enrolls it locally**, so every *future* meeting auto-labels that person — and you can back-fill past meetings, **Undo** a mistake, or **rename everyone** in one click. No calendar or contact access; identity comes only from the voice.

It's a bookmarkable dashboard: visit the URL any time to see your latest notes. With the background "web" agent installed, it stays up even when you haven't run anything by hand.

---

## 🗺️ The pipeline

```mermaid
flowchart TD
    P[🎙️ Plaud device] --> PC[☁️ Plaud Cloud]
    PC -->|polled every 30 min<br/>Plaud's official connector| W[⚙️ Local Worker]
    W --> T[📝 Whisper<br/>transcribe locally · free<br/>or on DeepInfra, if chosen]
    W --> D[👥 pyannote<br/>who spoke when]
    D --> V[🔊 Voiceprint match<br/>attach real names]
    T --> O[🤖 Your AI · OpenAI or Claude<br/>title · summary · action items]
    V --> O
    O --> N[📄 Notion page · or · 🗄️ Local note<br/>📎 + audio]

    classDef local fill:#eaf7ea,stroke:#3a9d3a,color:#143;
    classDef ext fill:#fdeceb,stroke:#c0392b,color:#411;
    class W,T,D,V,N local;
    class P,PC,O ext;
```

<sub>🟩 green = **on your Mac** · 🟥 red = **leaves the machine** (Plaud's own sync is unavoidable; your chosen AI gets transcript *text* only; Notion — if you pick it — also gets the audio, and so does DeepInfra if you choose it for transcription).</sub>

---

## 🧠 How it works, in plain English

1. **🎙️ You record** a meeting on your Plaud device.
2. **☁️ Plaud syncs** the recording to its own cloud (the only third party in the chain, and unavoidable with Plaud).
3. **⏰ Every 30 minutes** a background agent wakes up and asks Plaud, through Plaud's official connector, "anything new?" — and downloads any new audio to your Mac.
4. **📝 Transcribe** — new audio is transcribed *on your Mac* with Whisper. **Nothing is uploaded to transcribe, and it costs nothing.** (Or, if you chose DeepInfra in the wizard, the audio is sent there and the same Whisper model transcribes it in minutes, for about 3¢ per hour of audio.)
5. **👥 Figure out who spoke** — the audio is split into speakers, and each voice is matched against your private **voiceprint library** to attach real names (or `Guest N` if it's not confident).
6. **🤖 Summarize** — the labeled transcript *text* goes to the AI you chose (OpenAI or Claude), which writes a **title**, **overview**, **topic sections**, and **action items** (always in English).
7. **📄 Publish** — a note is created in Notion or your local app, with the attendees, the full transcript, and the **recording you can play back**.

As long as your Mac is on, notes appear by themselves — usually within ~30 minutes of a recording reaching Plaud's cloud.

---

## 💸 What it costs

| | |
|---|---|
| 🎙️ **Transcription** | **Free** — runs locally on your Mac (MLX Whisper). Optional **DeepInfra**: $0.00045 / audio-minute (~3¢ / hour, ~$1–$3 per 100 meetings). |
| 👥 **Speaker ID** | **Free** — local voiceprints. |
| 🤖 **Summaries** | You pay your **AI provider** directly (OpenAI/Anthropic), per their token prices. |

The AI **only writes the summary** — it never transcribes. Cost scales with transcript length (meeting duration), so the wizard shows a **range per 100 meetings**, e.g. Claude Opus 4.8 ≈ **$5–$15 / 100 meetings**:

- **Low** ≈ a short (~20-min) English meeting.
- **High** ≈ a long (~70-min), dense, or non-English meeting (non-Latin scripts tokenize to noticeably more).
- The **number of speakers barely changes it** — content length is what matters.

Cheaper models (Haiku, GPT-5 mini/nano) drop this to cents per 100 meetings; the wizard lists every option with its own range so you can choose.

---

## 🔒 Privacy at a glance

The whole point: **sensitive data stays on the machine**, with narrow, deliberate exceptions you opt into during setup.

| Data | Where it goes | Leaves your Mac? |
|---|---|---|
| 🔊 Raw audio (transcription) | Local Whisper — or DeepInfra, if you choose it | ❌ Never by default · ✅ *only if you choose **DeepInfra** transcription* (DeepInfra says it doesn't store or train on it) |
| 🧬 Voiceprints (biometric) | Local SQLite | ❌ **Never** |
| 👥 Diarization / speaker matching | Local pyannote | ❌ Never |
| 📝 Transcript **text** | Your AI (OpenAI/Claude), for the summary | ✅ *The one egress for summaries* |
| 📎 Recording **audio** | Notion (embedded, playable) | ✅ *Only if you choose the **Notion** destination* |
| 🗂️ Keys, logs, processed-ledger | Local files | ❌ Never |
| 🔔 Meeting **title** + page link | Your Telegram bot, as a "processed" note | ✅ *Only if you set `PLAUD_NOTIFY_PROCESSED=1`* (off by default) |

- Choose the **Local** destination and local transcription, and **nothing but the transcript text** ever leaves (for the AI summary); the audio and everything else stay on `127.0.0.1`.
- **Plaud is read-only to us** — the worker only lists recordings and downloads their audio; it never changes anything in your Plaud account.
- **Plaud Cloud** is the one unavoidable third party (it's how the device syncs at all). Your Plaud login is kept on this Mac, in `~/.plaud/`.
- The web app binds to `127.0.0.1`; secrets are written to `worker/.env` at `chmod 600` and are never committed.

---

## 👥 Who's talking — speaker identification (voiceprint-only)

We transcribe and diarize ourselves, so naming people is ours to do — **without any calendar or call-history access**.

```mermaid
flowchart LR
    A[🔊 a speaker's voice] --> B[256-d embedding]
    B --> C{best match in<br/>voiceprint library?}
    C -->|cosine ≥ 0.75| D[✅ real name]
    C -->|below 0.75| E[🕶️ Guest N]
```

- **Diarization** (who-spoke-when) runs locally (pyannote 3.1), producing a 256-d embedding per anonymous speaker.
- A **persistent local voiceprint library** (SQLite) stores known people and names them across **in-person, phone, and call** recordings alike.
- **Multi-prototype matching (precision-first):** each person keeps *every* enrolled raw sample as its own **prototype** (one per acoustic condition), plus a running-average centroid as fallback. A new voice scores against the **best-matching prototype**, not a washed-out average.
- **Threshold = cosine ≥ 0.75**, calibrated by leave-one-out (0.55 admitted impostor matches; 0.75 cuts that sharply while genuine speakers still clear it). Below it, a voice stays an ephemeral **`Guest N`** rather than risk a wrong name — *we prefer more Guests over a mis-attribution.*
- **Speech no speaker covers:** each transcript line goes to the speaker whose turn it overlaps most. A stray line just outside every turn (a trailing "Thanks." within 1 second) goes to the nearest speaker; anything further out is speech the diarizer missed, or a Whisper hallucination, and is shown as **`Unclear`**, which is never listed as an attendee. Before 2026-12-04 these lines became an extra `Guest N` who never really spoke.
- **Name voices in the app:** the **Speaker Key** lets you hear a snippet and name a voice in one click. That enrolls it, so future meetings auto-label it; you can back-fill the past, **Undo**, or **rename across every meeting**. (CLI helpers in `worker/scripts/` do the same headlessly.)

---

## 🌐 Language handling

- **Transcript stays in the original spoken language.** Whisper detects only *one* language per file, so a meeting that opens in English would otherwise get its Chinese/Hindi speech **translated**. To prevent that, meetings detected as substantially **Chinese** are transcribed **per speaker-block**, keeping each speaker's Chinese/English verbatim.
- **Hindi/Hinglish stays on the fast single pass** (per-block produced loop/garble junk on rapidly code-switched audio, so it's gated to Chinese only).
- **The single pass's language is checked against the whole meeting.** Whisper picks it from the first 30 seconds alone, so a mostly-English meeting that opens in Hindi came out as garbled Devanagari, and others came out in Urdu or Tamil script. About 20 clips spread across the meeting vote, and if Whisper's pick isn't English and most clips disagree, the meeting is transcribed in their language. An English pick is kept: an English pass over Hindi-heavy speech still reads well, while forcing Hindi there gave a patchy transcript.
- **Title, overview, sections, and action items are always in English**, even for non-English meetings, so skimming and downstream automation stay consistent.

---

## ⏰ When it runs (automation)

Driven by a **`launchd` agent** (`com.plaudautomation`). It is **polling, not push** — Plaud never notifies us; the agent checks on a timer.

```mermaid
flowchart LR
    A([⏰ every 30 min<br/>+ login / wake]) --> B[1 · List your<br/>recordings in Plaud]
    B --> D{2 · Any new<br/>recordings?}
    D -->|yes| E[run the full<br/>pipeline → note]
    D -->|no| F([💤 log & sleep])
    E --> F
    F -. 30 min later .-> A
```

- **Cadence:** every **30 minutes** (`StartInterval 1800`) **+ at login and on wake** (`RunAtLoad`). A sleeping Mac defers the timer and fires it on wake, so it self-catches-up.
- **Idempotent:** a local processed-ledger means reruns **update a note in place, never duplicate**; a skip-list ignores junk recordings.
- **Two agents:** the **worker** (the pipeline, every 30 min) and an always-on **web** agent that keeps the dashboard at `127.0.0.1:8787` up. The setup wizard installs both for you; the templates live in [`deploy/launchd/`](deploy/launchd/).
- **Logs:** `worker/state/automation.log`.

> [!IMPORTANT]
> **Three caveats on "fully automated":**
> - 🖥️ The agents only run while **this Mac is on and awake** (user LaunchAgents, not a server). Powered off ⇒ nothing runs until it's back, then it catches up.
> - 🔁 The **Plaud device → Plaud Cloud** hop is Plaud's *own* sync, not ours. A recording must reach Plaud's cloud before we can touch it; everything after that is automatic.
> - 🔑 The **Plaud login** lasts about a week between uses. If it lapses, runs stop with a "Plaud login expired" alert; reconnect with the wizard's **Connect Plaud** (or `worker/scripts/plaud_login.py`).

---

## 📄 What a finished note looks like

```
┌──────────────────────────────────────────────────────┐
│ ✅ Patent Strategy & Inventory App | 02 Jun 26 | 21:33 │ ← AI-written title
├──────────────────────────────────────────────────────┤
│ ▶ ━━━━━━━━━━━━━━━━━ 0:00 / 27:14            🔊 audio   │ ← playable recording
│                                                        │
│ ### Overview            • crisp summary bullets…       │
│ ### <Topic>             • detailed bullets…            │
│ ### Action Items        ☐ Sam: **Send the spec**     │
│ ──────────────────────────────────────────────         │
│ 📋 Metadata   👥 Attendees (N)   🎙️ Full Transcript     │
└──────────────────────────────────────────────────────┘
```

| Section | Source |
|---|---|
| 📎 Embedded / playable audio | the recording's mp3 (uploaded to Notion, or served locally) |
| Title, Date/Time/Duration | **AI title** + the recording's start time and duration from Plaud |
| Overview, Topics, Action Items | your AI over the speaker-labeled transcript |
| Action-item **owner** | local voiceprint identification (else blank, never `null`) |
| Attendees + transcript labels | local Whisper diarization + voiceprint match |

> Plaud has **no** attendee metadata — without the local voiceprint step, *every* speaker and owner would be `Guest`/blank. Identification is what makes these match the quality of real Circleback notes.

---

## ⚡ Caching & cheap re-renders

Transcription (MLX Whisper, or DeepInfra if chosen) and diarization (pyannote) are the slow stages. Everything is **cached on disk** keyed by recording id (`state/transcripts/`, `state/diar_full/`, …). Re-rendering after you name a voice **re-identifies only** — caches are reused for free, and just the AI step (or a local relabel) re-runs.

---

## 🧾 Reference

<details>
<summary><b>🔌 How the worker reads Plaud</b></summary>

The worker runs Plaud's official MCP server, [`@plaud-ai/mcp`](https://www.npmjs.com/package/@plaud-ai/mcp) (pinned in `worker/src/plaud_worker/plaud.py`), and talks to it over stdio. `npx` downloads it the first time; after that the worker starts the downloaded copy with `node` directly — no npm, no registry lookup — and only falls back to `npx` if that copy is missing or won't start.

| What | How |
|---|---|
| List recordings | `list_files` (paged; Plaud leaves out trashed recordings) |
| Fetch one recording + audio | `get_file` → a short-lived download URL for the audio (Ogg Opus) |
| Log in | `login` opens Plaud's Authorize page in your browser; tokens are saved in `~/.plaud/` and refreshed automatically |
| Check the login | `get_current_user` (`plaud_login.py --check`, and the wizard's Connect Plaud status) |
| Transcript / speakers | Not used — we transcribe and diarize locally |

Recordings processed before the switch from Riffado (Oct 2026) keep their old id as the ledger key; `ledger.source_ids` maps their Plaud id to it, so they are never processed twice.
</details>

<details>
<summary><b>🔐 Design decisions</b></summary>

- **Sync layer:** Plaud's official MCP connector (`@plaud-ai/mcp`), read-only — list recordings, download audio.
- **Transcription:** local Whisper on Apple Silicon (MLX `large-v3`) by default, or the same `large-v3` on DeepInfra (`transcription_provider` in the wizard, or `TRANSCRIPTION_PROVIDER=deepinfra` + `DEEPINFRA_API_KEY` in `worker/.env`). No automatic fallback between them: if DeepInfra fails, the recording is marked failed and retried on the next run. pyannote diarization always runs locally.
- **Identification:** voiceprint-only (no calendar), multi-prototype matching at cosine ≥ 0.75, precision-first.
- **Language:** transcript in the original spoken language (per-block for Chinese-heavy meetings); summaries always English.
- **Summaries:** OpenAI **or** Anthropic, chosen in the wizard; your key, your model. Anthropic is restricted to structured-output models (opus-4-8 / sonnet-4-6 / haiku-4-5).
- **Destination:** Notion (Circleback-style template + embedded audio) **or** a local SQLite notes app served on `127.0.0.1`.
- **State store:** local SQLite (processed-ledger + voiceprint DB).
- **Secrets:** written to `worker/.env` (`chmod 600`); a shared `~/.config/env-variables/secrets.env` is honored as a fallback. Never committed.
</details>

<details>
<summary><b>📦 Scope (in / out)</b></summary>

**In scope** — read recordings from Plaud through its official connector on a 30-min timer; transcribe with Whisper (locally, or on DeepInfra if chosen); diarize + identify via the local voiceprint library; summarize with your chosen AI; write one idempotent note per recording (Notion or local); a local web app to read notes and name speakers.

**Out of scope** — anything after the note is written, Plaud hardware/consent policy, S3/SMTP/webhooks-to-third-parties.
</details>

---

## 🛠️ For developers

| | |
|---|---|
| `./run` | Bootstrap + launch the web app / wizard (Apple-Silicon gate, venv, uvicorn on `127.0.0.1:8787`) |
| `app/` | FastAPI web app — setup wizard, installer API, notes viewer, Speaker Key. Tests: `cd app && ../worker/.venv/bin/python -m pytest` |
| `worker/` | The pipeline (Plaud → Whisper → pyannote → voiceprints → summarizer → destination). Tests: `cd worker && .venv/bin/python -m pytest` |
| `deploy/` | The `launchd` agent templates |
| `docs/superpowers/` | Design specs + implementation plans |

Requires an Apple-Silicon Mac and Python 3.12. The web app is credential-free (it reads the local notes DB directly); only the worker holds provider keys.

---

## 📜 License

**MIT** — see [`LICENSE`](LICENSE). Plaud's MCP connector is fetched from npm at run time; it is not part of this repo.

---

*Built local-first. Your recordings are yours.*
