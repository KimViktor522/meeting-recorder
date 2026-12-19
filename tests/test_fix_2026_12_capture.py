"""Тесты захвата системного звука от 2026-12-14: лог+ретрай открытия loopback,
дооткрытие треков, system_no_data, device_changed по набору выходов, пропуск цифровой тишины.
python tests/test_fix_2026_12_capture.py"""
import os
import pathlib
import sys
import tempfile
import time
import types
import wave

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["MR_HOME"] = tempfile.mkdtemp(prefix="mr_cap_")

from meeting_recorder import capture, settings  # noqa: E402
import numpy as np  # noqa: E402

# ---------- W4: system_no_data — «не шлёт данные» отличается от «шлёт тишину» ----------
assert capture.silence_warnings(100, 0, 90, 90, 60, 120) == []  # старый вызов (6 аргументов) не сломан
assert capture.silence_warnings(200, 0, 190, 10, 60, 120) == ["system_silent"]
assert capture.silence_warnings(200, 0, 190, 10, 60, 120, sys_any_data=False) == ["system_no_data"]
assert capture.silence_warnings(30, 0, 0, 0, 60, 120, sys_any_data=False) == []  # рано: не прошло sys_limit


class FakeCbTrack:
    """Фейк Track: last_cb/t0 как у настоящего."""

    def __init__(self, last_cb, t0=100.0):
        self.last_cb, self.t0 = last_cb, t0


assert capture.system_no_data([FakeCbTrack(0.0), FakeCbTrack(0.0)]), "ни одного callback — no_data"
assert not capture.system_no_data([FakeCbTrack(0.0), FakeCbTrack(150.0)]), "один трек шлёт данные"
assert not capture.system_no_data([]), "пустой список — не no_data (system.wav обязан быть)"

# ---------- W5: device_changed — сравнение набора выходов с набором треков ----------
assert capture.system_track_name(0) == "system.wav"
assert capture.system_track_name(1) == "system2.wav"
assert capture.system_track_name(2) == "system3.wav"
assert capture.norm_endpoint_name("Динамики (HS-220) [Loopback]") == "динамики (hs-220)"
assert capture.missing_loopbacks(
    ["Динамики (Realtek Audio)", "Динамики (HS-220)"], ["Динамики (Realtek Audio)"]) == ["Динамики (HS-220)"]
assert capture.missing_loopbacks(["Speakers (USB) [Loopback]"], ["speakers (usb)"]) == [], "нормализация имён"
assert capture.missing_loopbacks(["A", "B"], ["a", "b"]) == []
assert capture.missing_loopbacks([], ["a"]) == []

# ---------- W1/W2: открытие loopback с логом и ретраями ----------
opened = {"n": 0}
DEVS = [{"name": "Good", "index": 0}, {"name": "Bad", "index": 1}]


class FlakyTrack:
    """Первый «Bad» бросает исключение (как не успевшая открыться USB-гарнитура)."""

    def __init__(self, pa, dev, path, sound_fn=None, fmt=None):
        self.name = dev["name"]
        opened["n"] += 1
        if dev["name"] == "Bad" and opened["n"] < 3:
            raise OSError("device unavailable")

    def close(self):
        pass


class DeadTrack:
    def __init__(self, pa, dev, path, sound_fn=None, fmt=None):
        raise OSError(f"cannot open {dev['name']}")

    def close(self):
        pass


folder = pathlib.Path(tempfile.mkdtemp(prefix="mr_open_"))
real_track, real_loop = capture.Track, capture.loopback_devices
capture.Track, capture.loopback_devices = FlakyTrack, (lambda pa, endpoint=None: DEVS)
try:
    tracks, errs = capture.open_system_tracks(None, folder, attempts=3, pause=0)
    assert [t.name for t in tracks] == ["Good", "Bad"], (tracks, errs)  # после ретрая открылись оба
    assert errs == [], errs

    capture.Track = DeadTrack
    tracks, errs = capture.open_system_tracks(None, folder, attempts=2, pause=0)
    assert tracks == [], tracks  # полный провал: ни одного трека после всех попыток
    assert len(errs) == 2, errs
finally:
    capture.Track, capture.loopback_devices = real_track, real_loop

log_text = (settings.data_dir() / "capture.log").read_text(encoding="utf-8")
assert "Bad" in log_text and "attempt 1/3" in log_text, log_text  # имя устройства + исключение в логе
assert "cannot open Bad" in log_text, log_text

# ---------- W3: дооткрытие треков (ensure_system_tracks на фейках) ----------
created = []


class FakePA:
    def __init__(self):
        self.terminated = False
        created.append(self)

    def terminate(self):
        self.terminated = True


class FakeTrack2:
    def __init__(self, pa, dev, path, sound_fn=None, fmt=None, lead_seconds=0.0):
        self.name, self.pa, self.path = dev["name"], pa, path
        self.lead_seconds = lead_seconds


ALL_LOOPBACKS = [{"name": "Динамики (Realtek Audio)", "index": 0},
                 {"name": "Динамики (HS-220)", "index": 1}]
real_ep, real_ld, real_track2 = capture.render_endpoint_for_exe, capture.loopback_devices, capture.Track
capture.render_endpoint_for_exe = lambda exe: "Динамики (HS-220)" if exe else None
capture.loopback_devices = lambda pa, endpoint=None: ALL_LOOPBACKS
capture.Track = FakeTrack2
try:
    sys.modules["pyaudiowpatch"] = types.ModuleType("pyaudiowpatch")
    sys.modules["pyaudiowpatch"].PyAudio = FakePA
    sys.modules["pyaudiowpatch"].paFloat32 = 1
    sys_folder = pathlib.Path(tempfile.mkdtemp(prefix="mr_ens_"))
    first = FakeTrack2(None, {"name": "Динамики (Realtek Audio)"}, "x")
    sess = types.SimpleNamespace(folder=sys_folder, system_tracks=[first], tracks=[first], _extra_pa=[],
                                 _sys_files=1, started=time.monotonic() - 300)
    # гарнитура подключили после старта: есть трек только для Realtek
    new = capture.Session.ensure_system_tracks(sess, "teams.exe")
    assert new == ["Динамики (HS-220)"], new
    assert [t.name for t in sess.system_tracks] == ["Динамики (Realtek Audio)", "Динамики (HS-220)"]
    assert len(sess.tracks) == 2, "новый трек попадает в общий список (stop, stream_stopped, greeting)"
    assert sess.system_tracks[1].path.name == "system2.wav", "файл дооткрытого трека — system2.wav"
    assert sess.system_tracks[1].lead_seconds > 0, "дооткрытый посреди сессии трек выравнивается lead-нулями"
    assert sess._sys_files == 2, sess._sys_files
    assert sess._extra_pa and not sess._extra_pa[0].terminated, "PyAudio дооткрытых треков живёт до stop"
    assert "loopback reopened" in (settings.data_dir() / "capture.log").read_text(encoding="utf-8")
    # повторный вызов: все выходы уже покрыты — ничего не открываем, PyAudio закрываем
    pa_count = len(created)
    new2 = capture.Session.ensure_system_tracks(sess, "teams.exe")
    assert new2 == [], new2
    assert len(created) == pa_count + 1 and created[-1].terminated
finally:
    capture.render_endpoint_for_exe, capture.loopback_devices, capture.Track = real_ep, real_ld, real_track2
    sys.modules.pop("pyaudiowpatch", None)

# ---------- W6: цифровая тишина не попадает в system16/audio.m4a ----------
from meeting_recorder import audio, process  # noqa: E402

rec = pathlib.Path(tempfile.mkdtemp(prefix="mr_sil_"))
sr = 48000
tone = (0.2 * 32767 * np.sin(2 * np.pi * 220 * np.arange(sr * 2) / sr)).astype(np.int16)
stereo = np.repeat(tone[:, None], 2, axis=1)
zeros = np.zeros((sr * 5, 2), dtype=np.int16)  # 5 секунд одних нулей: файл большой, звука нет


def write_wav(path, arr):
    w = wave.open(str(path), "wb")
    w.setnchannels(2)
    w.setsampwidth(2)
    w.setframerate(sr)
    w.writeframes(arr.tobytes())
    w.close()


write_wav(rec / "mic.wav", stereo)
write_wav(rec / "system.wav", stereo)
write_wav(rec / "system2.wav", zeros)  # больше 100 байт: старый фильтр по размеру его пропустил бы
meta = {"title": "T", "attendees": [], "titles": [], "rule": "", "action": "record",
        "project_rule": None, "start": "2026-12-14T10:00:00"}
process.prepare_audio(rec, meta)
pcm = audio.read_pcm(rec / "system16.wav")
assert len(pcm) < 40000, f"хвост из нулей system2.wav не должен растягивать канал: {len(pcm)}"
assert int(np.abs(pcm).max()) > 1000, "в системном канале должен остаться тон из system.wav"
assert (rec / "audio.m4a").stat().st_size > 1000, "audio.m4a должен быть собран"

# все системные каналы — цифровая тишина: system16 пустой, обработка не падает
rec2 = pathlib.Path(tempfile.mkdtemp(prefix="mr_sil2_"))
write_wav(rec2 / "mic.wav", stereo)
write_wav(rec2 / "system.wav", zeros)
process.prepare_audio(rec2, meta)
assert len(audio.read_pcm(rec2 / "system16.wav")) == 0, "одни нули — системный канал пустой"

print("test_fix_2026_12_capture OK")
