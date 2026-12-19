# Changelog

## 1.4.0
- Meeting folders now carry the recording start time, not just the date: `_Inbox\Встречи\<проект>\<дата>_<время>_<название>\` (e.g. `2026-12-16_18-03_Ручная запись`), so back-to-back meetings on the same day no longer collapse into `_2` names and each folder tells when it happened. Imports use the media file's timestamp, live recordings the moment recording started.
- The default minutes prompt (ru and en) now asks the LLM for a first «Тема»/«Topic» section: a 3-8 word title of what the meeting was actually about. The section needs no timecode source.
- Google Tasks notes now include the meeting time and that topic: «Из встречи «…» 2026-12-16 18:03 / Тема: … / Проект / Источник / Протокол». Protocols without a «Тема» section (older folders, custom prompts) fall back to the first meaningful line of «Итоги»/«Summary»; no fallback text — no topic line.
- The `{date}` placeholder passed to the minutes prompt now includes the time (e.g. `2026-12-16 18:03`).

## 1.3.7
- Fixed «Системный звук (собеседники)» going silent mid-recording: when a call starts, the headset may switch its audio mix mode (sample rate/profile) without re-creating the endpoint, and the WASAPI loopback track opened before the call keeps receiving digital silence while a fresh loopback of the same endpoint hears everything. Endpoint names do not change, so the existing re-open-by-name logic never fired. Now the first «system_silent» episode (2+ minutes of silence on all system tracks) rebuilds the system tracks from a fresh enumeration: the old files keep audio up to that moment, the new ones (next systemN.wav) are zero-padded from the session start, so the mixed «Собеседник» channel stays time-aligned (live-verified: new track hears the call, head = zeros, tail = call audio). The rebuild is rate-limited (once per 10 minutes, max 3 per session) — otherwise a silent stretch of a healthy meeting would re-trigger it every ~2 minutes (independent code review: 29 rebuilds / 20 GB of zeros per simulated quiet hour). Mid-session tracks opened by the regular endpoint re-open path get the same zero padding now; a partially deaf endpoint (one output deaf, another audible) stays a documented limitation.

## 1.3.6
- New setting «Моё имя (владелец записи)» on the Protocol tab (`protocol.owner_name`, default «Виктор Ким»): the minutes prompt now tells the LLM that the participant speaking from the recording's point of view («Я», the first speaker) is this person, so the Participants section and the Task table's Owner column use the full name instead of «Я» — no more «Я (Федя) (уточнить)». The note is appended to both the default prompt and a custom one; an empty value keeps the old behavior. Custom templates can also use the new `{owner_name}` placeholder.

## 1.3.5
- Document files whose names contain a meeting word («Текст_доклада_встреча_1_итог.md», «Презентация_встреча_1.pptx») no longer look like call windows: open meeting materials do not trigger the «Записать?» prompt.
- After answering «Пропустить» the app keeps listening to the microphone without recording: if a greeting («привет», «добрый день», …) is heard again in the live call at least 3 minutes after the answer, the «Записать?» question is offered again. The microphone ring buffer of the level meter (previously discarded audio) feeds the same light recognition model used for the post-start greeting.
- The diagnostics window now lists only windows that actually count as call candidates (noise and document windows hidden).

## 1.3.4
- After answering «Пропустить» the ask dialog is muted for only 2 minutes (was 10), so the next meeting asks almost right away.
- A skipped call is forgotten as soon as its windows disappear (leaving the meeting, the tab title changing back), even if the browser never releases the microphone session: re-entering the same Толк tab asks again. Previously the "one question per call" memory only cleared on the call "ending", which never happened while a browser tab silently held the microphone.
- Tray «Пропустить встречу» now applies the same 2-minute mute.

## 1.3.3
- Skipping a call by a rule (e.g. «Учёба ВШЭ») now shows a tray notification («Звонок пропущен правилом …») and a line in the events log; previously the skip was completely silent and looked like the detector not working.

## 1.3.2
- Fixed the missing «Записать?» prompt after "Skip": a browser tab (e.g. «Толк») holding the microphone session around the clock made the detector see a never-ending call, and the skip timeout could only be reset by the call ending, so no later meeting ever asked again. The skip timeout and the remembered answers now expire on their own (10 minutes / 6 hours).
- A browser holding the microphone is only a call when a meeting tab is actually open («Встреча…», "meeting", …) or the microphone carries a signal; a silently held session plus an open messenger tab no longer means a call.
- The app's own windows («Meeting Recorder — Настройки») are excluded from call-service windows: their titles contain "meeting" and could attribute the call to the app itself.
- Added the missing translation for the `system_no_data` warning; it crashed the main loop every 3 seconds during a recording whose system tracks received no data at all.

## 1.3.1
- The «Папка / Folder» field of a project now works: meetings of a project with a folder set are saved straight into that folder (`<date>_<title>` inside it). Projects without a folder keep the old layout (`<meetings folder>\_Inbox\Meetings\<project>`). Previously the field was displayed but ignored — every meeting went to `_Inbox` regardless.

## 1.3.0
- Settings window: the «Сохранить / Применить» button bar is packed first (bottom), so a tall tab (the new Tasks tab) can no longer push it out of the window; the Tasks tab is compacted to fit the 760×600 window (pending-list buttons share a row with the heading, smaller table). Regression-checked in the UI test.
- Google Tasks integration: after the minutes are written, the app parses the “Задачи / Action items” table, keeps only your tasks (configurable name list; unassigned tasks optional) and creates them in your Google Tasks via the Tasks API (OAuth refresh token, entered on the new “Задачи / Tasks” settings tab).
- Two modes: review (pending tasks are listed on the settings tab — edit title/due with a double click, create selected, skip selected) or auto (created right after the minutes; failures stay queued and repeat with `--retry`).
- “Срок / Due” parsing: relative words (сегодня/завтра/послезавтра, today/tomorrow), dd.mm(.yyyy), yyyy-mm-dd and Russian month names; unparsable values create the task without a due date.
- Task creation is idempotent: already created/skipped tasks are remembered in `tasks_state.json` per meeting, so re-processing never duplicates them.
- Task notes carry the meeting title, date, project, the transcript time reference and the path to the protocol file.

## 1.2.5
- Call detection is back to the 1.2.2 semantics: a call-service window (noise windows filtered) + a microphone signal is enough — the recording no longer depends on which process holds the microphone. This restores detection when a dictation app (hex) owns the microphone permanently and WASAPI does not list the real call app (ktalk) among mic users.
- Noise-title filter uses word stems, so Russian plural forms pass it too: the notification «Яндекс Телемост — 4 новых сообщения» (previously not matched by «новых сообщений») no longer triggers «Записать?».
- Among matching windows, a native call app (ktalk, YandexTelemost, Zoom, …) is preferred over a browser tab, so a leftover «Встреча — Толк» Chrome tab no longer attributes the call to chrome.exe.
- «Встреча», «Созвон», "meeting" added to the default call-services list: the real Контур.Толк meeting window is titled «Встреча - 40 минут» and was invisible to the detector before.
- A browser tab counts as a call window only when its title shows an actual meeting («Встреча…», "meeting", "join", …): a permanently open messenger tab («Толк - Google Chrome») plus background microphone signal used to mean "call" around the clock.
- A recording ends when the call window has closed and the microphone has been quiet (or released) longer than the grace period; a dictation app talking afterwards no longer keeps the recording alive, while an open meeting window with a muted microphone no longer cuts it.
- "hex" added to the default ignore list for microphone users.

## 1.2.4
- System audio (loopback) no longer records as noise/silence on devices whose WASAPI mix format is not 16-bit (e.g. 24-bit): loopback streams are now opened in float32 (the native WASAPI shared-mode format) and converted to 16-bit PCM by the recorder itself. Previously the raw 24-bit bytes were written/read as int16, producing residual noise in silence and distorted audio.
- Pasting into text fields now works with the Russian keyboard layout: physical Ctrl+V/Ctrl+C/Ctrl+A arrive with Cyrillic keysyms (м/с/ф), which the standard Entry bindings ignore. Edit fields now handle Ctrl combinations by keysym, character or virtual-key code, plus a right-click context menu (paste/copy/select-all).
- The “Протокол” tab: the model field is an editable dropdown with per-provider suggestions; the default Z.ai model is now glm-5.3-flash.

## 1.2.3
- Fixed call detection: the WASAPI session manager was queried with wrong interface IDs and a wrong vtable index, so the app could never find which process holds the microphone (it fell back to a fragile "service window + mic noise" guess that triggered on installer and notification windows). Windows service windows such as “Установщик Яндекс Телемоста” are no longer treated as calls.
- The “Записать?” answer is now honoured: choosing “Record” makes the recording permanent immediately, so the file is no longer deleted with the `no greeting` reason.
- Only one “Записать?” dialog per call; “Skip” silences it until the call ends.
- System audio (the other party) is recorded from every active output device, prioritising the device the call app actually plays to — previously only the default output was captured, and a call playing into another port was recorded as silence.
- Microphone level is now judged by RMS instead of the peak, so a quiet headset no longer produces false “mic is silent” warnings. Two thresholds are now used: “sound” (speech detection) and “device alive” (silence warnings, pause handling), so a quiet headset no longer triggers false warnings nor cuts a recording during pauses.
- A silent output device (loopback with no data) no longer breaks processing: empty system channels are skipped when the final audio is assembled.

## 1.2.2
- Call detection no longer depends on the Windows ConsentStore registry (stopped updating on newer Windows 11 builds). A lightweight continuous mic meter replaces the broken "which app holds the microphone" check: any service window + microphone signal = a call. The diagnosis snapshot now shows microphone signal status.
- "Skip" choice now silences the ask dialog for 10 minutes (previously the dialog could reappear immediately when the mic holder registry was empty).

## 1.2.1
- Launching the app while it is already running no longer silently exits: the running instance opens its status window and shows a tray notification (older installed builds get an explanatory message box instead).
- Detects more call apps: Контур.Толк (ktalk), 3CX.
- Meetings are now filed to `<output>/_Inbox/Встречи/<проект>/` (English UI: Meetings / Unassigned) instead of per-project folders.
- Calendar: several secret ICS links (one per line) plus optional Google Calendar API (OAuth refresh token, all account calendars).
- Long recordings are transcribed in 10-minute chunks (fixes MemoryError on 80+ minute calls); the status window shows the processing stage/progress.

## 1.2.0
- Optional "start on a greeting": the call is listened to locally and kept only after a greeting phrase is heard (editable list, fallback timer).

## 1.1.0
- Call detection now requires the window to belong to the same process that uses the microphone (fixes false starts); `--diagnose` mode.
- Recording diagnostics: live level bars, silence / stream / device-change warnings, manual Start and Stop.
- Minutes cite transcript timestamps; references are verified by code, unsourced items are flagged.
- Import of ready video/audio/transcript (VTT, SRT, TXT, MD) from the tray or `--import`.

## 1.0.0
- First public version: automatic call detection, rule-based recording (record / skip / ask), local transcription (faster-whisper), project assignment, meeting minutes via OpenAI-compatible APIs, Anthropic API or Claude Code CLI.
- Settings window (RU/EN), tray icon, ICS calendar support, encrypted API keys (DPAPI), Windows installer.
