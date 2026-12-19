"""Тесты переоткрытия системных треков от 2026-12-16 (оглохший loopback при смене
микс-режима гарнитуры): rebuild_silent_system_tracks + lead_seconds у Track.
R4/R5 — защита от цикла перестроек (ревью 16.12.2026), R6 — неудачный close(),
R7 — контракт выравнивания lead-файла в prepare_audio.
python tests/test_fix_2026_12_rebuild.py"""
import os
import pathlib
import sys
import tempfile
import time
import types
import wave

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["MR_HOME"] = tempfile.mkdtemp(prefix="mr_rb_")

from meeting_recorder import capture, settings  # noqa: E402

# ---------- R1: треки слышали звук недавно — ничего не переоткрываем ----------
created = []


class FakePA:
    def __init__(self):
        self.terminated = False
        created.append(self)

    def terminate(self):
        self.terminated = True

    def get_device_count(self):
        return 2

    def get_device_info_by_index(self, i):
        return [{"name": "Динамики (Realtek Audio)", "index": 0, "isLoopbackDevice": True},
                {"name": "Динамики (HS-220)", "index": 1, "isLoopbackDevice": True}][i]


class OldTrack:
    def __init__(self, name, sound_age):
        self.name = name
        self.last_sound = time.monotonic() - sound_age
        self.closed = False

    def close(self):
        self.closed = True


class OldTrackCloseFail(OldTrack):
    def close(self):
        raise OSError("stream close failed")


class NewTrack:
    """Фейк переоткрытого трека: запоминает lead_seconds, last_sound как у настоящего."""

    def __init__(self, pa, dev, path, sound_fn=None, fmt=None, lead_seconds=0.0):
        self.name, self.pa, self.path = dev["name"], pa, path
        self.lead_seconds, self.closed = lead_seconds, False
        self.last_sound = time.monotonic()

    def close(self):
        self.closed = True


def make_sess(tracks, folder, sys_files):
    return types.SimpleNamespace(folder=folder, system_tracks=tracks, tracks=list(tracks),
                                 _extra_pa=[], _sys_files=sys_files,
                                 _rebuild_last=0.0, _rebuild_count=0,
                                 started=time.monotonic() - 300, output_endpoint=None,
                                 mic=object())


sys.modules["pyaudiowpatch"] = types.ModuleType("pyaudiowpatch")
sys.modules["pyaudiowpatch"].PyAudio = FakePA
sys.modules["pyaudiowpatch"].paFloat32 = 1
real_track = capture.Track
capture.Track = NewTrack
try:
    folder = pathlib.Path(tempfile.mkdtemp(prefix="mr_rb1_"))
    fresh = OldTrack("Динамики (HS-220)", sound_age=10)
    sess = make_sess([fresh], folder, 1)
    assert capture.Session.rebuild_silent_system_tracks(sess) == [], "звук был недавно — rebuild не нужен"
    assert not fresh.closed and sess.system_tracks == [fresh]
    assert created == [], "ранний выход не создаёт PyAudio вовсе"

    # ---------- R2: оба трека молчат 200 с — переоткрытие с lead и новыми именами ----------
    folder = pathlib.Path(tempfile.mkdtemp(prefix="mr_rb2_"))
    old1 = OldTrack("Динамики (Realtek Audio)", sound_age=200)
    old2 = OldTrack("Динамики (HS-220)", sound_age=200)
    sess = make_sess([old1, old2], folder, 2)
    opened = capture.Session.rebuild_silent_system_tracks(sess)
    assert opened == ["Динамики (Realtek Audio) -> system3.wav", "Динамики (HS-220) -> system4.wav"], opened
    assert old1.closed and old2.closed, "старые треки закрыты"
    assert [t.name for t in sess.system_tracks] == ["Динамики (Realtek Audio)", "Динамики (HS-220)"], \
        "имена эндпоинтов сохранены (device_changed/ensure по имени не ломаются)"
    assert len(sess.tracks) == 3, "mic + два новых трека"
    assert all(t.lead_seconds > 250 for t in sess.system_tracks), "lead-забивка от начала сессии"
    assert sess._sys_files == 4, sess._sys_files
    assert sess._rebuild_count == 1, sess._rebuild_count
    assert sess._extra_pa and not sess._extra_pa[-1].terminated, "PyAudio переоткрытых треков живёт до stop"
    log_text = (settings.data_dir() / "capture.log").read_text(encoding="utf-8")
    assert "system track rebuilt: Динамики (HS-220) -> system4.wav" in log_text, log_text

    # ---------- R4: повторный эпизод сразу после успеха — cooldown глушит (защита от цикла) ----------
    pa_count = len(created)
    assert capture.Session.rebuild_silent_system_tracks(sess, silent_seconds=0) == [], \
        "rebuild не чаще REBUILD_COOLDOWN"
    assert len(created) == pa_count, "cooldown не создаёт PyAudio вовсе"
    assert sess._rebuild_count == 1, sess._rebuild_count

    # ---------- R5: лимит перестроек на сессию ----------
    folder = pathlib.Path(tempfile.mkdtemp(prefix="mr_rb5_"))
    old1 = OldTrack("Динамики (Realtek Audio)", sound_age=200)
    sess = make_sess([old1], folder, 1)
    sess._rebuild_count = capture.REBUILD_MAX
    assert capture.Session.rebuild_silent_system_tracks(sess) == [], "больше REBUILD_MAX — отказ"
    assert len(created) == pa_count and not old1.closed, "лимит не создаёт PyAudio и не трогает треки"

    # ---------- R6: неудачный close() старого трека — остаётся в списках живым ----------
    # (новые треки открываются ДО закрытия старых: при неуспешном close() на этом эндпоинте
    # пишут оба — дубль безвреден для max-abs-микса, но живой стрим не осиротает)
    folder = pathlib.Path(tempfile.mkdtemp(prefix="mr_rb6_"))
    old1 = OldTrack("Динамики (Realtek Audio)", sound_age=200)
    old2 = OldTrackCloseFail("Динамики (HS-220)", sound_age=200)
    sess = make_sess([old1, old2], folder, 2)
    opened = capture.Session.rebuild_silent_system_tracks(sess)
    assert opened == ["Динамики (Realtek Audio) -> system3.wav", "Динамики (HS-220) -> system4.wav"], opened
    assert old1.closed and not old2.closed, "неудачный close() не выдаёт за успех"
    assert old2 in sess.system_tracks and old2 in sess.tracks, \
        "живой стрим не осиротает: stop() обязан его закрыть"
    assert len(sess.system_tracks) == 3, sess.system_tracks
    log_text = (settings.data_dir() / "capture.log").read_text(encoding="utf-8")
    assert "close failed (kept)" in log_text, log_text

    # ---------- R3: один трек открыться не может — заменён только успешный ----------
    class FlakyNew(NewTrack):
        def __init__(self, pa, dev, path, sound_fn=None, fmt=None, lead_seconds=0.0):
            if dev["name"] == "Динамики (HS-220)":
                raise OSError("cannot open")
            super().__init__(pa, dev, path, sound_fn, fmt, lead_seconds)

    capture.Track = FlakyNew
    folder = pathlib.Path(tempfile.mkdtemp(prefix="mr_rb3_"))
    old1 = OldTrack("Динамики (Realtek Audio)", sound_age=200)
    old2 = OldTrack("Динамики (HS-220)", sound_age=200)
    sess = make_sess([old1, old2], folder, 2)
    opened = capture.Session.rebuild_silent_system_tracks(sess)
    assert opened == ["Динамики (Realtek Audio) -> system3.wav"], opened
    assert old1.closed and not old2.closed, "неоткрытый старый трек остаётся живым"
    assert old2 in sess.system_tracks and old2 in sess.tracks, "старый трек не выпадает из списков"
    assert sess._extra_pa, "частичный успех тоже держит PyAudio"
finally:
    capture.Track = real_track
    sys.modules.pop("pyaudiowpatch", None)

# ---------- R7: контракт выравнивания — lead-файл клеится в system16 по своей позиции ----------
from meeting_recorder import audio, process  # noqa: E402

rec = pathlib.Path(tempfile.mkdtemp(prefix="mr_align_"))
sr = 48000
tone = (0.3 * 32767 * np.sin(2 * np.pi * 440 * np.arange(sr * 2) / sr)).astype(np.int16)


def write_wav(path, arr):
    w = wave.open(str(path), "wb")
    w.setnchannels(2)
    w.setsampwidth(2)
    w.setframerate(sr)
    w.writeframes(arr.tobytes())
    w.close()


write_wav(rec / "mic.wav", np.zeros((sr * 4, 2), dtype=np.int16))                 # микрофон молчит
write_wav(rec / "system.wav", np.zeros((sr * 5, 2), dtype=np.int16))              # цифровая тишина: отбросится
# как после rebuild: 2 c lead-нулей от начала сессии + 2 c реального звука
write_wav(rec / "system4.wav", np.concatenate([np.zeros((sr * 2, 2), dtype=np.int16),
                                               np.repeat(tone[:, None], 2, axis=1)]))
meta = {"title": "T", "attendees": [], "titles": [], "rule": "", "action": "record",
        "start": "2026-12-16T22:00:00"}
process.prepare_audio(rec, meta)
pcm = audio.read_pcm(rec / "system16.wav").astype(np.float32)
first = int(np.argmax(np.abs(pcm) > 0.5))
assert 32000 - 50 <= first <= 32000 + 50, f"тон должен встать на 2 c (сэмпл ~32000), а не {first}"
print("test_fix_2026_12_rebuild OK")
