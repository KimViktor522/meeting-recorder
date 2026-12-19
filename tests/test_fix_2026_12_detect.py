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

# ---------- 1.3.2: браузер-держатель микрофона - звонок только со словом встречи или сигналом ----------
assert capture.match_call([("chrome.exe", CHROME)], [("Толк - Google Chrome", CHROME)], CFG["services"]) is None, \
    "зомби-звонок: браузер держит сессию микрофона, сигнала нет, слова встречи нет"
assert capture.match_call([("chrome.exe", CHROME)], [("Толк - Google Chrome", CHROME)], CFG["services"], signal=True) == \
    ("chrome.exe", ["Толк - Google Chrome"]), "сигнал на микрофоне - вкладка мессенджера считается"
assert capture.match_call([("chrome.exe", CHROME)], [("Встреча — Толк - Google Chrome", CHROME)], CFG["services"]) == \
    ("chrome.exe", ["Встреча — Толк - Google Chrome"]), "слово встречи - звонок даже в тишине"
assert capture.match_call([("chrome.exe", CHROME)], [("Толк - Google Chrome", CHROME),
                                                     ("Joining the meeting — Толк - Google Chrome", CHROME)],
                          CFG["services"]) == ("chrome.exe", ["Joining the meeting — Толк - Google Chrome"]), \
    "вкладки без слова встречи отфильтрованы"

# ---------- 1.3.2: «Пропустить» и память ответов устаревают без «конца звонка» ----------
import time

from meeting_recorder import app as app_mod, i18n

a = app_mod.App()
a.skipped, a.skip_deadline = True, 0.0
a.asked = {"старый": 0.0, "свежий": time.monotonic()}
a.forget_stale(time.monotonic())
assert not a.skipped, "просроченный «Пропустить» снимается даже при вечном «звонке» (регресс 1.3.1)"
assert "старый" not in a.asked and "свежий" in a.asked, "память ответов чистится по TTL"
a.asked = {"свежий": time.monotonic()}
a.forget_stale(time.monotonic() + app_mod.ASKED_TTL + 1)
assert not a.asked, "по истечении TTL забывается всё"

# ---------- 1.3.2: все коды предупреждений имеют перевод (регресс KeyError warn_system_no_data) ----------
for code in ("mic_silent", "system_silent", "system_no_data", "stream_stopped", "device_changed"):
    assert f"warn_{code}" in i18n.S, f"нет перевода warn_{code}"
assert "rule_skip_notify" in i18n.S and "{}" in i18n.S["rule_skip_notify"][0], "нет текста уведомления о пропуске по правилу"

# ---------- 1.3.4: пропущенный звонок забывается, когда его окна исчезли ----------
a2 = app_mod.App()
exe2 = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
a2.asked = {(exe2, ("Встреча — Толк - Google Chrome",)): 0.0, (exe2, ("Толк - Google Chrome",)): 0.0}
a2.prune_asked({"windows": [("Толк - Google Chrome", exe2), ("Блокнот", None)]})
assert (exe2, ("Встреча — Толк - Google Chrome",)) not in a2.asked, \
    "вышел из встречи (окно исчезло) - решение забыто, перезаход спросит снова"
assert (exe2, ("Толк - Google Chrome",)) in a2.asked, "живая вкладка решение держит"
assert app_mod.SKIP_MUTE == 120, "тишина после «Пропустить» - 2 минуты, не 10"

# ---------- 1.3.5: файлы материалов (.md/.pptx) - не окна звонка ----------
assert capture.is_noise_title("Текст_доклада_встреча_1_итог.md - Google Chrome"), "файл материалов - не звонок"
assert capture.is_noise_title("Презентация_встреча_1.pptx - PowerPoint")
assert not capture.is_noise_title("Встреча - 40 минут")
assert not capture.is_noise_title("telemost.yandex.ru - Google Chrome"), "адрес сайта - не расширение файла"
assert capture.service_call_windows([("Текст_доклада_встреча_1_итог.md - Google Chrome", CHROME)], CFG["services"]) == [], \
    "вкладка .md не создаёт «звонок» по слову встречи"

# ---------- 1.3.5: кольцо микрофона без записи + переспрос по приветствию ----------
import numpy as np

m = capture.MicMeter()
m.rate, m.ch = 8000, 1
m.ring.append((time.monotonic() - 1, np.full(8000, 1000, dtype=np.int16)))
clip = m.tail(10)
assert clip.dtype == np.float32 and len(clip) == 16000, "tail: 1 с при 8 кГц -> 16000 сэмплов 16 кГц"

a3 = app_mod.App()
key3 = (exe2, ("Встреча — Толк - Google Chrome",))
a3.asked = {key3: time.monotonic()}
a3.skipped = True
a3.allow_reask(key3)
assert not a3.asked and not a3.skipped, "приветствие без записи снимает запрет переспроса"

print("test_fix_2026_12_detect OK")
