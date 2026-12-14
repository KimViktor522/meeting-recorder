"""Тесты исправлений от 2026-12-09: детект (COM), один вопрос на звонок, ответ «Записать»,
фильтр служебных окон, пороги звука. python tests/test_fix_2026_12.py"""
import os
import pathlib
import sys
import tempfile
import types

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["MR_HOME"] = tempfile.mkdtemp(prefix="mr_fix_")

from meeting_recorder import capture, rules, settings  # noqa: E402

SVC = ["Телемост", "Толк", "Zoom"]
CHROME_EXE = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
TELEHOST_EXE = r"C:\Program Files\Yandex\YandexTelemost\YandexTelemost.exe"

# ---------- C1: COM-слой: верные IID и индексы ----------
assert capture._IID_SessionManager2 == "{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}", capture._IID_SessionManager2
assert capture._IID_SessionControl2 == "{BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D}", capture._IID_SessionControl2
assert capture._IDX_GET_PROCESS_ID == 14, capture._IDX_GET_PROCESS_ID
assert capture._IDX_SESSION_STATE == 3, capture._IDX_SESSION_STATE

# ---------- C4: служебные окна не считаются звонком ----------
assert capture.is_noise_title("Установщик Яндекс Телемоста")
assert capture.is_noise_title("Яндекс Телемост\xa0— 26 новых сообщений")
assert capture.is_noise_title("YandexTelemost Updater")
assert not capture.is_noise_title("Телемост — встреча — Google Chrome")
users = [("chrome.exe", CHROME_EXE)]
assert capture.match_call(users, [("Установщик Яндекс Телемоста", TELEHOST_EXE)], SVC) is None
assert capture.match_call(users, [("Яндекс Телемост — 26 новых сообщений", TELEHOST_EXE)], SVC) is None
assert capture.match_call(users, [("Телемост — встреча — Google Chrome", CHROME_EXE)], SVC) is not None
assert capture.service_windows([("Установщик Яндекс Телемоста", TELEHOST_EXE)], SVC) == []

# ---------- C6: пороги звука (RMS вместо пика) ----------
import numpy as np  # noqa: E402
quiet = (np.random.default_rng(0).normal(0, 38, 4096)).astype(np.int16)   # шум фона ~RMS 0.0012, пик ~0.005
loud = (np.random.default_rng(1).normal(0, 4000, 4096)).astype(np.int16)  # речь
assert not capture.has_sound(quiet), "тихий фон не должен считаться звуком"
assert capture.has_sound(loud), "речь должна считаться звуком"
assert not capture.has_sound(np.zeros(1024, dtype=np.int16))

# ---------- C3: идентификатор звонка один на один звонок ----------
from meeting_recorder.app import App  # noqa: E402
ident1 = App.call_identity("chrome.exe", ["Телемост — встреча"], CHROME_EXE)
ident2 = App.call_identity("chrome.exe", ["Телемост — встреча"], CHROME_EXE)
ident3 = App.call_identity("chrome.exe", ["Телемост — другой"], CHROME_EXE)
assert ident1 == ident2, "тот же звонок — тот же ключ"
assert ident1 != ident3, "другое окно — другой звонок"

# ---------- C2: ответ «Записать» сохраняет запись (без GUI и без записи файлов) ----------
class FakeSession:
    def __init__(self):
        self.pending = True
        self.manual = False
        self.meta = {"title": "t"}
        self.call_key = "chrome.exe"
        self.call_exe = CHROME_EXE
        self.call_identity = ident1
        self.deadline = None
        self.started = 0.0


class FakeApp(App):
    """App без трея/UI: проверяем логику ответа и завершения."""
    def __init__(self):
        self.cfg = settings.load()
        self.session = None
        self.skipped = False
        self.skip_deadline = 0.0
        self.ask_open = False
        self.asked = {}
        self.events_log = []
        self.finished = []

    def event(self, text):
        self.events_log.append(text)

    def log(self, text):
        self.events_log.append(text)

    def set_status(self, *a):
        pass

    def activate(self, session, why):
        if self.session is session and session.pending:
            session.pending = False
            session.meta["trigger"] = why
            self.event(f"GREETING -> recording ({why})")

    def finish(self, discard=False, reason=""):
        s, self.session = self.session, None
        minimum = 5 if s.manual else self.cfg["min_record_seconds"]
        if s.pending and not s.manual:
            discard, reason = True, reason or "no greeting"
        self.finished.append((discard, reason, s.pending))


app = FakeApp()
app.session = FakeSession()
app.answer(app.session, "record")
assert app.session is not None, "сессия не должна закрываться ответом «Записать»"
assert app.session.pending is False, "ожидание приветствия должно сниматься"
assert any("GREETING -> recording (user answer)" in e for e in app.events_log), app.events_log
# запись после ответа «Записать» не выбрасывается как «no greeting»
app.finish(reason="call ended")
assert app.finished[-1][0] is False, app.finished
assert app.finished[-1][2] is False, "pending должен быть снят до finish"

app2 = FakeApp()
app2.session = FakeSession()
app2.answer(app2.session, "skip")
assert app2.session is None, "ответ «Пропустить» закрывает сессию"
assert app2.skipped is True, "пропуск запоминаем"
assert app2.finished[-1][0] is True, "при пропуске файл удаляется"

# ---------- C3: «Пропустить» не сбрасывается, пока приложение держит микрофон ----------
users_alive = [("chrome.exe", CHROME_EXE)]
assert capture.has_mic_user(users_alive, CHROME_EXE), "приложение с микрофоном должно определяться"
assert not capture.has_mic_user(users_alive, TELEHOST_EXE), "чужое приложение не должно считаться держателем"
assert capture.has_mic_user([("chrome.exe", None)], CHROME_EXE) is False, "без пути exe сравнение невозможно"

# ---------- T5: обработка не ломается на пустом втором loopback-канале ----------
import wave  # noqa: E402
from meeting_recorder import audio, process  # noqa: E402

rec = pathlib.Path(tempfile.mkdtemp(prefix="mr_rec_"))
sr = 16000
tone = (0.2 * 32767 * np.sin(2 * np.pi * 220 * np.arange(sr * 2) / sr)).astype(np.int16)
stereo = np.repeat(tone[:, None], 2, axis=1)
for name in ("mic.wav", "system.wav"):
    w = wave.open(str(rec / name), "wb")
    w.setnchannels(2)
    w.setsampwidth(2)
    w.setframerate(48000)
    w.writeframes(stereo.tobytes())
    w.close()
(rec / "system2.wav").write_bytes(b"")  # молчащий выход: loopback не отдал данных
meta = {"title": "T", "attendees": [], "titles": [], "rule": "", "action": "record",
        "project_rule": None, "start": "2026-12-09T10:00:00"}
process.prepare_audio(rec, meta)
assert (rec / "system16.wav").stat().st_size > 1000, "системный канал должен быть непустым"
assert (rec / "audio.m4a").stat().st_size > 1000, "audio.m4a должен быть собран"
pcm = audio.read_pcm(rec / "system16.wav")
assert len(pcm) > 1000 and int(np.abs(pcm).max()) > 1000, "в системном канале должен быть звук"

# ---------- T6: порог «устройство живо» не путает тихую гарнитуру с тишиной ----------
from meeting_recorder import capture  # noqa: E402

rng = np.random.default_rng(7)
noise = (rng.standard_normal(4096) * 0.0013 * 32768).astype(np.int16)   # фон HS-220
silence = np.zeros(4096, dtype=np.int16)
assert capture.is_alive(noise), "фон гарнитуры должен считаться живым сигналом"
assert not capture.is_alive(silence), "полная тишина — устройство не живое"
assert not capture.has_sound(noise), "фон не должен считаться звуком/речью"
speech = (rng.standard_normal(4096) * 0.02 * 32768).astype(np.int16)
assert capture.has_sound(speech), "речь должна считаться звуком"

print("test_fix_2026_12 OK")
