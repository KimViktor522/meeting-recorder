# Meeting Recorder

**Automatic audio recording of online meetings for Windows — with local transcription, project sorting and AI-written minutes.**
[Русская версия](README.ru.md)

Works with any call app that runs on your PC (Zoom, Google Meet, Microsoft Teams, Yandex Telemost, Bitrix24, ControlTalk, 3CX, Discord…): it records your microphone and the system sound, so there is nothing to integrate. No video is recorded.

## Features
- **Auto-detects calls** (microphone in use + a call app window) — nothing to click.
- **Recording rules**: *record*, *skip* or *ask* by keywords in the calendar event title, attendees or window title. Skip meetings that the service already records (e.g. classes, customer calls); record those nobody records (daily stand-ups).
- **Local transcription** with [faster-whisper](https://github.com/SYSTRAN/faster-whisper): audio never leaves your PC. Choose the model (tiny … large-v3) in the settings.
- **Projects**: every meeting goes through `_Inbox`. The project is selected by a rule, the calendar title, or words in the conversation. Unclassified meetings go to `Unassigned`. A project with a folder set keeps its meetings right in that folder instead.
- **Minutes**: sections *Topic / Participants / Summary / Decisions / Action items / Open questions* via any OpenAI-compatible API (OpenAI, Z.ai, OpenRouter, your own), the Anthropic API, a local **Ollama**, or Claude Code CLI. Or turn it off and keep transcripts only.
- **Calendar**: several secret ICS links (one per calendar; Google, Yandex, Outlook) or the Google Calendar API with your own OAuth refresh token (all calendars of the account).
- **Google Tasks**: your action items from the minutes are created in Google Tasks automatically — review them first or let the app create them right away.
- Tray icon, settings window (English / Russian), start with Windows, API keys encrypted with Windows DPAPI.

## Install
**Installer:** download `MeetingRecorder-Setup.exe` from the [Releases](../../releases) page and run it.
**From source** (Python 3.10+, Windows):
```powershell
git clone https://github.com/KimViktor522/meeting-recorder; cd meeting-recorder
python -m venv .venv; .venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python run.py
```

## First run
1. The settings window opens. Add **projects** and **recording rules**.
2. **Transcription** tab: pick a model and press *Download* (small ≈ 485 MB is a good start for a laptop without GPU).
3. *(Optional)* **Minutes** tab: choose a provider, paste an API key, press *Test*. **Calendar** tab: paste your ICS link.
4. Close the window — the app keeps running in the tray. Click the icon to open settings again.

Results appear under `<meetings folder>\_Inbox\Meetings\<project>\<date>_<time>_<title>\`, or `_Inbox\Встречи\` with the Russian interface. Each folder contains `audio.m4a` and `transcript.md` when available, plus `protocol.md` when minutes are enabled. The left audio channel is your microphone and the right channel is the system audio. Move reviewed results to the project folder. The recorder clears generated intermediate files after saving the audio and transcript. Imported originals explicitly kept by the user stay in the meeting folder.

## How a call is detected
A call = a window whose title contains a name from *Call apps* (not a service window: installers and notifications such as "Яндекс Телемост — 4 новых сообщения" are filtered out) **plus a microphone signal**. Which process holds the microphone does not matter: WASAPI does not list every app, and a dictation tool may own the microphone permanently. If the microphone holder *is* the window's application, that alone also triggers detection. Among matching windows, a native call app (ktalk.exe, YandexTelemost.exe, Zoom…) is preferred over a browser tab. A browser tab counts only when its title shows an actual meeting («Встреча…», "meeting", "join", "telemost…"): a permanently open messenger tab («Толк - Google Chrome») plus background microphone signal must not mean "call" around the clock.
A call ends when its window closes and the microphone has been quiet (or released) longer than the grace period — a dictation tool talking into the microphone afterwards does not extend the recording.
To see what the detector sees during a real call: tray → *Status & diagnostics* → *What the detector sees*, or run `MeetingRecorder.exe --diagnose` (writes `diagnose.log` in the data folder). If your service is not detected, add a word from its window title to *Call apps* (the meeting window of Контур.Толк is titled "Встреча - 40 минут", so the list includes «Встреча»).

## What gets recorded
- **Microphone** — your voice (default input device).
- **System audio** — the other party: captured from every active output device, prioritising the one the call app actually plays to. With several outputs (headphones + speakers), the other party is still recorded when the call plays into a non-default device.

The "Record?" prompt appears once per call; "Record" makes the recording permanent immediately (the file is kept), "Skip" silences further prompts until the call ends.

## Start on a greeting
Optional (*Greeting* tab). After a call is detected the app listens locally with a small model and keeps nothing until it hears a phrase such as "good morning" or "здравствуйте". Then recording is kept from the start of the call; if the call ends without a greeting, the temporary audio is deleted. If no greeting is heard for N minutes, recording starts anyway (0 = never). The phrase list is editable.

## Recording diagnostics
Tray → **Status & diagnostics**: live level bars for the microphone and system audio, buttons **Start recording / Stop** (manual recordings never auto-stop), and an event log. During any recording you get a tray notification if the microphone is silent for 1 min, system audio is silent for 2 min, the capture stream stops, or the default audio device changes.

## Verifiable minutes
Every decision, action item and open question carries the time of the transcript fragment it came from: `[12:34]`, a link to `audio.m4a#t=754`. The code checks each reference against the transcript: nonexistent ones are removed, items without a source are marked `⚠ no source`, and a summary line is added at the end.

## Google Tasks
After the minutes are written, the app parses the “Action items” table and creates **your** tasks in Google Tasks via the Tasks API (the “Tasks (Google)” tab: your names as the minutes write them, the target Google Tasks list, an OAuth Client ID / secret / refresh token with the Tasks scope — secrets are DPAPI-encrypted). Two modes: *review here before creating* (a pending list — double click edits title/due, “Create selected” / “Skip selected”) or *create right after the minutes* (failures stay queued and repeat with `--retry`). Due dates understand «сегодня/завтра» (today/tomorrow), `dd.mm(.yyyy)`, `yyyy-mm-dd` and “15 января”; an unparsable due creates the task without a date. Task notes carry the meeting with its date and time, the meeting topic from the minutes, project, source time and the path to the minutes. Re-processing never duplicates: created and skipped tasks are remembered in `tasks_state.json` next to the minutes.

## Import a ready recording or transcript
Tray → **Import a meeting…** (or `MeetingRecorder.exe --import call.mp4 --transcript call.vtt --title "Sync" --project Alpha`). Accepts video/audio (audio is extracted; video is not kept unless you tick *keep a copy*) and/or a ready transcript (VTT, SRT, TXT, MD, with or without timestamps and speaker names). With a ready transcript no speech recognition runs. It then goes through the same *project → minutes* pipeline — handy for meetings your rules skip because the service records them itself.

## Privacy and legal
- Audio and transcripts stay on your PC. **Only the transcript text** is sent to the minutes provider you choose (use Ollama to keep everything local).
- **Recording conversations may require consent of the participants depending on your country. Tell people they are being recorded. You are responsible for complying with the law.**
- Data folder: `%APPDATA%\MeetingRecorder` (config, logs). API keys and the ICS link are stored encrypted for your Windows user.

## Limitations
- Windows 10/11 only; default audio devices are used. Headphones are recommended (otherwise the microphone also hears the speakers).
- Speakers are separated only as *Me / Other*, not by person.
- Detection relies on the call window title containing a name from the *Call apps* list (General tab); add yours if needed.

## Develop
```powershell
python tests\test_all.py            # tests
powershell -File build.ps1          # MeetingRecorder.exe + installer (needs Inno Setup 6)
```
Structure: `meeting_recorder/` — `app.py` (tray, main loop), `capture.py` (detect, record), `process.py` (pipeline), `ui.py` (settings), `rules.py`, `ics.py`, `llm.py`, `models.py`, `settings.py`, `i18n.py`.

## License
MIT — see [LICENSE](LICENSE).
