"""Тесты детекта звонка от 2026-12-14 (схема 1.2.2): шумовые стемы, предпочтение нативного
приложения звонка, call_alive (окно+сигнал; диктовка hex не продлевает звонок).
python tests/test_fix_2026_12_detect.py"""
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["MR_HOME"] = tempfile.mkdtemp(prefix="mr_det_")

from meeting_recorder import capture, settings  # noqa: E402

CFG = {"services": ["Толк", "Телемост", "Telemost", "Встреча"], "ignore_mic_apps": []}
KTALK = r"C:\Program Files\Контур\ktalk.exe"
TELE = r"C:\Program Files\Yandex\YandexTelemost\YandexTelemost.exe"
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
HEX = r"C:\Users\v.kim\AppData\Local\hex\hex.exe"

# ---------- шумовые окна: стемы вместо слов (регресс «— 4 новых сообщения» 15:57) ----------
assert capture.is_noise_title("Яндекс Телемост\xa0— 4 новых сообщения"), "падеж «сообщения» должен фильтроваться"
assert capture.is_noise_title("Яндекс Телемост — 26 новых сообщений")
assert capture.is_noise_title("Установщик Яндекс Телемоста")
assert capture.is_noise_title("Обновление Яндекс Телемоста")
assert capture.is_noise_title("Telemost Updater")
assert not capture.is_noise_title("Встреча - 40 минут"), "окно встречи — не шум"
assert not capture.is_noise_title("Яндекс Телемост")

# ---------- новые ключевые слова: окно встречи Толк видно детектору ----------
svc = capture.service_windows([("Встреча - 40 минут", KTALK), ("Яндекс Телемост\xa0— 4 новых сообщения", TELE)],
                              CFG["services"])
assert svc == [("Встреча - 40 минут", KTALK)], svc
assert "Встреча" in settings.DEFAULTS["services"] and "hex" in settings.DEFAULTS["ignore_mic_apps"]

# ---------- классификация exe ----------
assert capture.exe_kind(TELE) == "call" and capture.exe_kind(KTALK) == "call"
assert capture.exe_kind(CHROME) == "browser"
assert capture.exe_kind(r"C:\Windows\System32\notepad.exe") == "other"
assert capture.exe_kind(None) == "other"

# ---------- выбор основного окна: нативное приложение звонка, не вкладка браузера ----------
picked = capture.pick_call_window([("Встреча — Толк - Google Chrome", CHROME), ("Встреча - 40 минут", KTALK)])
assert picked == (KTALK, ["Встреча - 40 минут"]), picked  # регресс «Решение: ЗВОНОК (chrome.exe)»
picked = capture.pick_call_window([("Встреча — Толк - Google Chrome", CHROME),
                                   ("Joining the meeting — Толк - Google Chrome", CHROME)])
assert picked == (CHROME, ["Встреча — Толк - Google Chrome", "Joining the meeting — Толк - Google Chrome"]), picked
picked = capture.pick_call_window([("Встреча - 40 минут", None)])
assert picked == ("Встреча - 40 минут", ["Встреча - 40 минут"]), picked
assert capture.pick_call_window([]) is None

# ---------- match_call без изменений: держатель микрофона + его окно ----------
call = capture.match_call([("ktalk.exe", KTALK)], [("Встреча - 40 минут", KTALK)], CFG["services"])
assert call == ("ktalk.exe", ["Встреча - 40 минут"]), call
assert capture.match_call([("hex.exe", HEX)], [("Встреча - 40 минут", KTALK)], CFG["services"]) is None, \
    "чужой держатель микрофона с окном ktalk — не звонок"

# ---------- call_alive: кого считает «звонок идёт» ----------
assert capture.call_alive(CFG, {"users": [("ktalk.exe", KTALK)], "svc": [], "signal": False}, KTALK), \
    "держатель микрофона — приложение звонка"
assert capture.call_alive(CFG, {"users": [("hex.exe", HEX)], "svc": [("Встреча - 40 минут", KTALK)], "signal": True}, KTALK), \
    "окно сервиса + сигнал на микрофоне (держатель — диктовка)"
assert not capture.call_alive(CFG, {"users": [("hex.exe", HEX)], "svc": [], "signal": True}, KTALK), \
    "диктовка после звонка (окно закрыто) запись не продлевает"
assert not capture.call_alive(CFG, {"users": [("hex.exe", HEX)], "svc": [("Встреча - 40 минут", KTALK)], "signal": False}, KTALK), \
    "окно есть, микрофон молчит дольше запаса — звонок кончился"
assert capture.call_alive(CFG, {"users": [("hex.exe", HEX)], "windows": [("Встреча - 40 минут", KTALK)],
                                "signal": True}, KTALK), "снимок без 'svc' — окна пересчитываются"

# ---------- вкладка браузера — окно звонка только со словом встречи ----------
cw = capture.service_call_windows([("Толк - Google Chrome", CHROME), ("Встреча - 40 минут", KTALK),
                                   ("Встреча — Толк - Google Chrome", CHROME),
                                   ("telemost.yandex.ru - Google Chrome", CHROME)], CFG["services"])
assert ("Толк - Google Chrome", CHROME) not in cw, "открытый мессенджер — не звонок"
assert ("Встреча - 40 минут", KTALK) in cw and ("Встреча — Толк - Google Chrome", CHROME) in cw
assert ("telemost.yandex.ru - Google Chrome", CHROME) in cw, "pre-join страница телемоста — звонок"
assert not capture.call_alive(CFG, {"users": [], "windows": [("Толк - Google Chrome", CHROME)],
                                    "signal": True}, CHROME), \
    "мессенджер-вкладка + фоновый сигнал микрофона — не звонок (регресс diagnose 18:46)"

print("test_fix_2026_12_detect OK")
