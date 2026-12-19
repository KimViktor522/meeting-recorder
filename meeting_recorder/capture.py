"""Захват звука и детект звонка (Windows): микрофон + системный звук (WASAPI loopback) в два WAV.

Звонок = окно с названием сервиса + сигнал на микрофоне (держателя можно не знать:
WASAPI видит не все приложения, а микрофон может держать диктовка). Совпадение
«держатель микрофона = приложение окна» — дополнительный триггер."""
import collections
import ctypes
import datetime as dt
import os
import pathlib
import re
import sys
import threading
import time
import wave
import winreg
from ctypes import wintypes

import numpy as np

from . import settings

CONSENT = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"
_CLSID_MMEnumerator = "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
_IID_MMEnumerator = "{A95664D2-9614-4F35-A746-DE8DB63617E6}"
# IAudioSessionManager2 и IAudioSessionControl2: рабочие IID (проверено пробой на Windows 11).
# Раньше стояли неверные — Activate/QueryInterface падали «Интерфейс не поддерживается».
_IID_SessionManager2 = "{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}"
_IID_SessionControl2 = "{BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D}"
# Индексы методов IAudioSessionControl2 в vtable (IUnknown + IAudioSessionControl + сам Control2).
# GetProcessId = 14; 12/13 — строковые идентификаторы сессии (там мусор).
_IDX_SESSION_STATE = 3
_IDX_GET_PROCESS_ID = 14
RING_SECONDS = 20
# Порог «есть звук». Уровень считаем по RMS (устойчивее пика), пик — запасной критерий.
# Тихая гарнитура HS-220: фон RMS ≈ 0.0012, пик ≈ 0.003; речь заметно выше.
RMS_SOUND = 0.0025
PEAK_SOUND = 0.008
SOUND_LEVEL = 0.004  # legacy-порог (пик), оставлен для совместимости
# «Устройство живо» — порог ниже фонового шума гарнитуры (RMS ≈ 0.0013, пик ≈ 0.006):
# нужен, чтобы тихий микрофон не считался отключённым.
RMS_ALIVE = 0.0005
PEAK_ALIVE = 0.002


class _GUID(ctypes.Structure):
    _fields_ = [("d1", ctypes.c_ulong), ("d2", ctypes.c_ushort), ("d3", ctypes.c_ushort), ("d4", ctypes.c_ubyte * 8)]


# ---------- детект ----------
def mic_users(ignore):
    """Приложения, которые сейчас держат микрофон: [(ключ, путь к exe | None)].
    Источник 1 — активные WASAPI-сессии (реестр ConsentStore на новых Windows 11 перестал
    обновляться и молчит даже во время звонка); источник 2 (запасной) — тот реестр."""
    ignore = [x.strip().lower() for x in ignore if x.strip()] + [pathlib.Path(sys.executable).name.lower()]  # себя не считаем
    found, seen = [], set()

    def add(key, key_path):
        k = (key_path or key).lower()
        if k in seen:
            return
        seen.add(k)
        found.append((key, key_path))

    me = os.getpid()
    for pid in mic_pids_live():
        if pid == me:
            continue
        exe = _pid_exe_path(pid)
        if exe and not any(x in exe.lower() for x in ignore):
            add(pathlib.Path(exe).name, exe)

    for sub in (CONSENT, CONSENT + r"\NonPackaged"):
        try:
            root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub)
        except OSError:
            continue
        for i in range(winreg.QueryInfoKey(root)[0]):
            name = winreg.EnumKey(root, i)
            if name == "NonPackaged" or any(x in name.lower() for x in ignore):
                continue
            try:
                key = winreg.OpenKey(root, name)
                if winreg.QueryValueEx(key, "LastUsedTimeStop")[0] == 0 and winreg.QueryValueEx(key, "LastUsedTimeStart")[0] != 0:
                    add(name, name.replace("#", "\\") if "#" in name else None)
            except OSError:
                continue
    return found


def user_exe(key, key_path):
    """Путь к exe пользователя микрофона по паре (key, key_path) из mic_users."""
    if key_path:
        return key_path
    return key.replace("#", "\\") if "#" in key else key


def has_mic_user(users, exe):
    """Держит ли микрофон именно это приложение (сравнение по пути exe)."""
    if not exe:
        return False
    target = os.path.normcase(os.path.abspath(exe))
    for key, key_path in users:
        p = user_exe(key, key_path)
        if p and os.path.normcase(os.path.abspath(p)) == target:
            return True
    return False


def _pid_exe_path(pid):
    k = ctypes.windll.kernel32
    k.OpenProcess.restype = wintypes.HANDLE
    h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        buf, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        return buf.value if k.QueryFullProcessImageNameW(wintypes.HANDLE(h), 0, buf, ctypes.byref(size)) else None
    finally:
        k.CloseHandle(wintypes.HANDLE(h))


def has_sound(samples, rms_limit=None, peak_limit=None):
    """Есть ли звук в блоке int16: RMS выше порога ИЛИ пик выше запасного порога.
    RMS вместо пика: тихий микрофон гарнитуры даёт пик ~0.003, но речь — заметно выше RMS."""
    if samples is None or len(samples) == 0:
        return False
    x = np.asarray(samples, dtype=np.float32) / 32768.0
    rms_limit = RMS_SOUND if rms_limit is None else rms_limit
    peak_limit = PEAK_SOUND if peak_limit is None else peak_limit
    if float(np.sqrt(float((x ** 2).mean()))) >= rms_limit:
        return True
    return float(np.abs(x).max()) >= peak_limit


def is_alive(samples):
    """Устройство живо (сигнал выше фонового шума) — для проверки «микрофон не отключён»."""
    return has_sound(samples, RMS_ALIVE, PEAK_ALIVE)


def _guid(s):
    g = _GUID()
    h = s.strip("{}")
    g.d1, g.d2, g.d3 = int(h[:8], 16), int(h[9:13], 16), int(h[14:18], 16)
    tail = h[19:].replace("-", "")
    g.d4 = (ctypes.c_ubyte * 8)(*(int(tail[i:i + 2], 16) for i in range(0, 16, 2)))
    return g


# ---------- COM-слой (WASAPI) ----------
def _com_method(obj, idx, restype, *ats):
    """Метод COM-объекта по индексу vtable."""
    from ctypes import c_void_p, HRESULT, POINTER
    vtbl = ctypes.cast(ctypes.cast(obj, ctypes.POINTER(c_void_p)).contents, ctypes.POINTER(c_void_p))
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *ats)(vtbl[idx])
    return lambda *a: fn(obj, *a)


def _com_release(obj):
    try:
        _com_method(obj, 2, ctypes.c_ulong)()  # IUnknown.Release
    except Exception:
        pass


def _com_qi(obj, iid_s):
    """QueryInterface -> указатель или None."""
    from ctypes import c_void_p, HRESULT, POINTER, byref
    out = c_void_p()
    try:
        hr = _com_method(obj, 0, HRESULT, POINTER(_GUID), POINTER(c_void_p))(byref(_guid(iid_s)), byref(out))
    except Exception:
        return None
    return out if hr == 0 else None


def _com_new(clsid_s, iid_s):
    """CoCreateInstance -> указатель или None."""
    from ctypes import c_void_p, byref
    out = c_void_p()
    if ctypes.windll.ole32.CoCreateInstance(byref(_guid(clsid_s)), None, 23, byref(_guid(iid_s)), byref(out)) != 0:
        return None
    return out


def _endpoint_guid(dev):
    """Идентификатор эндпоинта вида {0.0.0.0}.{guid} (нужен для имени из реестра)."""
    from ctypes import c_void_p, HRESULT, POINTER, byref
    buf = c_void_p()
    try:
        if _com_method(dev, 5, HRESULT, POINTER(c_void_p))(byref(buf)) != 0 or not buf:
            return None
    except Exception:
        return None
    try:
        eid = ctypes.wstring_at(buf)
    except Exception:
        return None
    finally:
        try:
            ctypes.windll.ole32.CoTaskMemFree(buf)
        except Exception:
            pass
    return eid.rsplit(".", 1)[-1].strip("{}") if eid else None


_PROP_RE = re.compile(r"^\{([0-9A-Fa-f-]+)\},(\d+)$")


def _endpoint_display_name(guid, flow=0):
    """Имя устройства из реестра MMDevices: «Динамики (HS-220)» — как в PortAudio.
    flow: 0 — вывод (Render), 1 — захват (Capture)."""
    if not guid:
        return None
    kind = "Render" if flow == 0 else "Capture"
    path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\%s\{%s}\Properties" % (kind, guid)
    try:
        k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path)
    except OSError:
        return None
    desc, suffix = None, {}
    for i in range(winreg.QueryInfoKey(k)[1]):
        name, val, typ = winreg.EnumValue(k, i)
        if typ != winreg.REG_SZ or not isinstance(val, str):
            continue
        m = _PROP_RE.match(name.strip())
        if not m:
            continue
        prop, pid = m.group(1).upper(), int(m.group(2))
        if prop == "A45C254E-DF1C-4EFD-8020-67D146A850E0" and pid == 2:
            desc = val
        elif prop == "B3F8FA53-0004-438E-9003-51A46E139BFC" and pid in (6, 26) \
                and val and "\\" not in val and len(val) < 40:
            suffix[pid] = val  # 26 — имя контейнера (точное), 6 — имя драйвера (запасное)
    tail = suffix.get(26) or suffix.get(6)
    if desc and tail:
        return "%s (%s)" % (desc, tail)
    return desc


def _session_list(dev):
    """Активные сессии эндпоинта: [(state, pid)]. Ошибка одного эндпоинта не роняет опрос."""
    from ctypes import c_void_p, c_ulong, c_int, HRESULT, POINTER, byref
    mgr = c_void_p()
    try:
        if _com_method(dev, 3, HRESULT, POINTER(_GUID), ctypes.c_ulong, c_void_p, POINTER(c_void_p))(
                byref(_guid(_IID_SessionManager2)), 23, None, byref(mgr)) != 0 or not mgr:
            return []
    except Exception:
        return []
    try:
        lst = c_void_p()
        if _com_method(mgr, 5, HRESULT, POINTER(c_void_p))(byref(lst)) != 0 or not lst:
            return []
        try:
            cnt = c_int()
            if _com_method(lst, 3, HRESULT, POINTER(c_int))(byref(cnt)) != 0:
                return []
            out = []
            for j in range(cnt.value):
                sess = c_void_p()
                try:
                    if _com_method(lst, 4, HRESULT, c_int, POINTER(c_void_p))(j, byref(sess)) != 0:
                        continue
                    state = c_ulong()
                    if _com_method(sess, _IDX_SESSION_STATE, HRESULT, POINTER(c_ulong))(byref(state)) != 0:
                        continue
                    pid = None
                    c2 = _com_qi(sess, _IID_SessionControl2)
                    if c2:
                        try:
                            p = c_ulong()
                            if _com_method(c2, _IDX_GET_PROCESS_ID, HRESULT, POINTER(c_ulong))(byref(p)) == 0:
                                pid = p.value
                        finally:
                            _com_release(c2)
                    out.append((state.value, pid))
                finally:
                    _com_release(sess)
            return out
        finally:
            _com_release(lst)
    finally:
        _com_release(mgr)


def _endpoints(flow):
    """Активные эндпоинты потока: [(guid, имя, dev)]; flow: 1 — захват, 0 — вывод."""
    from ctypes import c_void_p, c_int, HRESULT, POINTER, byref
    ep = _com_new(_CLSID_MMEnumerator, _IID_MMEnumerator)
    if not ep:
        return []
    out = []
    try:
        devices = c_void_p()
        if _com_method(ep, 3, HRESULT, c_int, c_int, POINTER(c_void_p))(flow, 1, byref(devices)) != 0:
            return []
        try:
            n = c_int()
            if _com_method(devices, 3, HRESULT, POINTER(c_int))(byref(n)) != 0:
                return []
            for i in range(n.value):
                dev = c_void_p()
                if _com_method(devices, 4, HRESULT, c_int, POINTER(c_void_p))(i, byref(dev)) != 0:
                    continue
                guid = _endpoint_guid(dev)
                out.append((guid, _endpoint_display_name(guid, flow), dev))
        finally:
            _com_release(devices)
    finally:
        _com_release(ep)
    return out


def mic_pids_live():
    """PID процессов с активным потоком записи на устройствах захвата (WASAPI-сессии).
    На новых Windows 11 реестр ConsentStore перестал обновляться, поэтому это основной источник."""
    try:
        return _mic_pids_wasapi()
    except Exception:
        return set()


def _mic_pids_wasapi():
    """IAudioSessionManager2 через сырой ctypes: PID активных capture-сессий всех микрофонов."""
    from ctypes import c_ulong
    ctypes.windll.ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED; поток уже занят другой моделью
    pids = set()
    for _guid_, _name, dev in _endpoints(1):
        try:
            for state, pid in _session_list(dev):
                if state == 1 and pid:  # AudioSessionStateActive
                    pids.add(pid)
        finally:
            _com_release(dev)
    return pids


def render_endpoint_for_exe(exe_name):
    """Имя устройства вывода, в которое играет приложение exe_name (None — не нашли)."""
    if not exe_name:
        return None
    base = os.path.basename(exe_name.replace("#", "\\")).lower()
    if not base:
        return None
    for _guid_, name, dev in _endpoints(0):
        try:
            for state, pid in _session_list(dev):
                if state != 1 or not pid:
                    continue
                p = _pid_exe_path(pid)
                if p and os.path.basename(p).lower() == base:
                    return name
        finally:
            _com_release(dev)
    return None


def _exe_of_hwnd(hwnd):
    k, u = ctypes.windll.kernel32, ctypes.windll.user32
    pid = wintypes.DWORD()
    u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    k.OpenProcess.restype = wintypes.HANDLE
    h = k.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        buf, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        return buf.value if k.QueryFullProcessImageNameW(wintypes.HANDLE(h), 0, buf, ctypes.byref(size)) else None
    finally:
        k.CloseHandle(wintypes.HANDLE(h))


def is_own_window(exe):
    """Окно самого приложения? Его заголовки («Meeting Recorder — Настройки») содержат
    «meeting» из «Сервисов звонков», и при сигнале на микрофоне звонок приписывался
    собственному окну настроек (recorder.log 14.12.2026 19:03)."""
    return bool(exe) and os.path.normcase(exe) == os.path.normcase(sys.executable)


def windows_with_exe():
    """Видимые окна с заголовком: [(заголовок, путь к exe процесса окна)].
    Окна самого приложения исключены (см. is_own_window)."""
    user32, out = ctypes.windll.user32, []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                exe = _exe_of_hwnd(hwnd)
                if not is_own_window(exe):
                    out.append((buf.value, exe))
        return True
    user32.EnumWindows(cb, 0)
    return out


def same_app(key, key_path, exe):
    """Окно принадлежит приложению, которое держит микрофон? exe — путь процесса окна."""
    if not exe:
        return False
    exe_l = exe.lower()
    if key_path:
        return exe_l == key_path.lower()
    family = key.split("_")[0].lower()  # упакованное приложение: путь содержит имя пакета
    return len(family) >= 3 and ("\\" + family + "_") in exe_l


# Служебные окна приложений: заголовок содержит имя сервиса, но это не звонок
# («Установщик Яндекс Телемоста», «Яндекс Телемост — 4 новых сообщения»).
# Сте́мы, а не слова: заголовки бывают в разных падежах («новых сообщени…»).
NOISE_TITLE_MARKERS = ("установ", "обновлен", "новых сообщени", "новое сообщени",
                       "updat", "setup", "install", "проводник", "панель задач")

# Открытые материалы встречи (имя файла с «встреча» в заголовке окна документа) — не звонок.
_DOC_EXT_RE = re.compile(r"\.(md|txt|pdf|rtf|pptx?|docx?|xlsx?|one|ipynb)(?![\w.])", re.IGNORECASE)


def is_noise_title(title):
    """Служебное окно (установщик, уведомление, файл материалов) — не признак звонка."""
    low = (title or "").lower()
    return any(m in low for m in NOISE_TITLE_MARKERS) or bool(_DOC_EXT_RE.search(low))


def match_call(users, windows, services, signal=False):
    """Чистая логика: (ключ приложения, [заголовки]) для звонка либо None.
    Нужны одновременно: приложение держит микрофон И его же окно содержит название сервиса.
    Служебные окна (установщик, уведомления) отбрасываются. Если держатель - браузер, его
    вкладка считается окном звонка только со словом встречи или при сигнале на микрофоне:
    браузер может держать сессию микрофона сутками без всякого звонка (правка 1.3.2)."""
    svc = [s.strip().lower() for s in services if s.strip()]
    for key, key_path in users:
        browser = exe_kind(key_path or key) == "browser"
        titles = [t for t, exe in windows
                  if same_app(key, key_path, exe) and any(s in t.lower() for s in svc)
                  and not is_noise_title(t)
                  and (not browser or is_browser_meeting_title(t) or signal)]
        if titles:
            return key, titles
    return None


def service_windows(windows, services):
    """Окна с названием сервиса: [(заголовок, exe)]. Служебные окна отброшены."""
    svc = [s.strip().lower() for s in services if s.strip()]
    return [(t, e) for t, e in windows if any(s in t.lower() for s in svc) and not is_noise_title(t)]


# Известные exe приложений звонка и браузеров. Окно нативного приложения звонка
# предпочитается вкладке браузера: вкладка «Встреча — Толк» живёт в Chrome и после звонка,
# и без поправки звонок приписывался бы chrome.exe (см. recorder.log за 09–14.12.2026).
CALL_APP_EXES = ("ktalk", "telemost", "zoom", "teams", "skype", "discord", "bitrix", "3cx", "trueconf")
BROWSER_EXES = ("chrome", "msedge", "edge", "firefox", "opera", "yandex", "brave", "vivaldi", "safari", "browser")
_EXE_RANK = {"call": 0, "other": 1, "browser": 2}


def exe_kind(exe):
    """call / browser / other — для выбора основного окна звонка."""
    name = os.path.basename(exe or "").lower()
    if any(m in name for m in CALL_APP_EXES):
        return "call"
    if any(m in name for m in BROWSER_EXES):
        return "browser"
    return "other"


def pick_call_window(svc):
    """Основное окно звонка из окон сервиса: сначала нативное приложение звонка,
    затем прочие, вкладка браузера — последним. Возврат: (exe | заголовок, [заголовки])."""
    if not svc:
        return None
    best = min(svc, key=lambda it: _EXE_RANK[exe_kind(it[1])])
    if best[1]:
        titles = [t for t, e in svc if (e or "").lower() == best[1].lower()]
        return best[1], titles
    return best[0], [best[0]]  # exe неизвестен (тест-хук) — окно само себе ключ


# Вкладка браузера — окно звонка, только если в заголовке видна встреча: просто открытый
# мессенджер («Толк - Google Chrome») живёт днями и вместе с фоновым сигналом микрофона
# означал бы «звонок» круглосуточно (проверено diagnose.log 14.12.2026 18:46).
MEETING_TITLE_MARKERS = ("встреча", "созвон", "звонок", "meeting", "meet", "join", "call", "zoom", "telemost")


def is_browser_meeting_title(title):
    low = (title or "").lower()
    return any(m in low for m in MEETING_TITLE_MARKERS)


def service_call_windows(windows, services):
    """Окна, годящиеся для решения «звонок» по схеме «окно + сигнал»: окна сервиса, где для
    вкладок браузера дополнительно требуется слово встречи. Нативные приложения звонка
    (ktalk, Телемост…) считаются по любому ключевому слову."""
    return [(t, e) for t, e in service_windows(windows, services)
            if exe_kind(e) != "browser" or is_browser_meeting_title(t)]


class MicMeter:
    """Фоновый измеритель микрофона по умолчанию: last_sound — monotonic-время последнего сигнала.
    Замена «кто держит микрофон»: на новых Windows 11 ни ConsentStore, ни Activate(IAudioSessionManager2)
    не сообщают держателя, поэтому звонком считается окно сервиса + сигнал на микрофоне.
    Параллельно копит кольцевой буфер звука — источник для распознавания приветствий без записи."""

    def __init__(self):
        self.last_sound = None
        self.thread = None
        self.rate, self.ch = 16000, 1  # уточняются при открытии устройства
        self.ring = collections.deque()  # (время, int16-массив): последние ~RING_SECONDS

    def start(self):
        if not (self.thread and self.thread.is_alive()):
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()

    def _run(self):
        import pyaudiowpatch as pyaudio
        while True:
            pa = stream = None
            try:
                pa = pyaudio.PyAudio()
                wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
                mic = pa.get_device_info_by_index(wasapi["defaultInputDevice"])
                ch = max(1, min(2, int(mic["maxInputChannels"])))
                rate = int(mic["defaultSampleRate"])
                self.rate, self.ch = rate, ch
                stream = pa.open(format=pyaudio.paInt16, channels=ch, rate=rate,
                                 input=True, input_device_index=mic["index"], frames_per_buffer=800)
                while True:
                    data = stream.read(800, exception_on_overflow=False)
                    now = time.monotonic()
                    samples = np.frombuffer(data, dtype=np.int16)
                    # «Устройство живо» (фоновый уровень), а не «есть речь»: иначе пауза
                    # в разговоре обрывает запись.
                    if is_alive(samples):
                        self.last_sound = now
                    self.ring.append((now, samples.copy()))
                    while self.ring and now - self.ring[0][0] > RING_SECONDS:
                        self.ring.popleft()
            except Exception:
                time.sleep(3)
            finally:
                for closer in (lambda: stream.close(), lambda: pa.terminate()):
                    try:
                        closer()
                    except Exception:
                        pass

    def tail(self, seconds):
        """Последние `seconds` секунд микрофона как float32, 16 кГц, моно — как Track.tail, но без записи."""
        now = time.monotonic()
        chunks = [a for t, a in list(self.ring) if now - t <= seconds]
        if not chunks:
            return np.zeros(0, dtype=np.float32)
        mono = np.concatenate(chunks).reshape(-1, self.ch).mean(axis=1) / 32768.0
        n = int(len(mono) * 16000 / self.rate)
        return (np.interp(np.linspace(0, len(mono) - 1, n), np.arange(len(mono)), mono).astype(np.float32)
                if n else np.zeros(0, dtype=np.float32))


_meter = MicMeter()


def mic_meter():
    """Общий измеритель микрофона (запускает поток, если ещё не запущен)."""
    _meter.start()
    return _meter


def mic_signal_hold(cfg):
    """True — микрофон нес сигнал в последние mic_release_grace_seconds + 30 с.
    Держим дольше запаса на отпускание, чтобы тишина в звонке не обрывала запись."""
    _meter.start()
    return _meter.last_sound is not None and time.monotonic() - _meter.last_sound < cfg["mic_release_grace_seconds"] + 30


def snapshot(cfg):
    """Всё, что видит детектор: {'users','windows','call','call_exe','meter','signal','svc'}.
    Тест-хук MR_TEST_FLAG: файл, 1-я строка — «приложение», остальные — заголовки
    (считаются окнами этого приложения)."""
    flag = os.environ.get("MR_TEST_FLAG")
    if flag and pathlib.Path(flag).exists():
        lines = pathlib.Path(flag).read_text(encoding="utf-8").splitlines()
        app = (lines[0] if lines else "") or None
        titles = lines[1:]
        windows = [(t, None) for t in titles]
        svc = service_call_windows(windows, cfg["services"])
        return {"users": [(app, None)] if app else [], "windows": windows,
                "call": (app, titles) if app and titles else None, "call_exe": None, "meter": False,
                "signal": False, "svc": svc}
    users = mic_users(cfg["ignore_mic_apps"])
    windows = windows_with_exe()
    signal = mic_signal_hold(cfg)
    svc = service_call_windows(windows, cfg["services"])
    call = match_call(users, windows, cfg["services"], signal)
    call_exe = None
    meter = False
    if call:
        for key, key_path in users:
            if key == call[0]:
                call_exe = user_exe(key, key_path)
                break
    elif svc and signal:
        # Схема 1.2.2: окно сервиса + сигнал на микрофоне. Кому принадлежит микрофон —
        # неважно: держателя может не быть в списке (WASAPI не видит ktalk), а микрофон
        # может держать приложение диктовки (hex). Окно нативного приложения звонка
        # предпочитается вкладке браузера.
        call_exe, titles = pick_call_window(svc)
        call = (call_exe, titles)
        meter = True
    return {"users": users, "windows": windows, "call": call, "call_exe": call_exe, "meter": meter,
            "signal": signal, "svc": svc}


def call_alive(cfg, snap, call_exe):
    """Звонок ещё идёт? Достаточно одного: держатель микрофона — само приложение звонка,
    ИЛИ сигнал на микрофоне при открытом окне сервиса. Один лишь сигнал без окна (диктовка
    hex после звонка) и окно без сигнала (микрофон выключен, держателя в списке нет)
    звонок не продлевают."""
    if has_mic_user(snap.get("users") or [], call_exe):
        return True
    svc = snap.get("svc")
    if svc is None:  # снимок без "svc" (старая версия/рукотворный dict)
        svc = service_call_windows(snap.get("windows") or [], cfg["services"])
    return bool(svc) and bool(snap.get("signal"))


def describe(cfg, lang="ru"):
    """Текст для диагностики: что видит детектор прямо сейчас."""
    ru = lang == "ru"
    s = snapshot(cfg)
    svc = [x.strip().lower() for x in cfg["services"] if x.strip()]
    none = "нет" if ru else "none"
    windows = s["windows"]
    cand = service_windows(windows, cfg["services"])
    lines = [("Приложения с микрофоном: " if ru else "Apps using the microphone: ") + (", ".join(k.split("#")[-1] for k, _ in s["users"]) or none),
             ("Сигнал на микрофоне: " if ru else "Microphone signal: ") + (("есть" if ru else "yes") if mic_signal_hold(cfg) else (none if ru else "none")),
             ("Окна с названием сервиса: " if ru else "Windows with a call-app name: ")
             + ("; ".join(f"«{t}» <- {pathlib.Path(e).name if e else '?'}" for t, e in cand) or none)]
    if s["call"]:
        lines.append(("Решение: ЗВОНОК (" if ru else "Decision: CALL (") + s["call"][0].split("#")[-1] + ")")
    else:
        lines.append("Решение: не звонок (нужно: окно сервиса + сигнал на микрофоне, или держатель микрофона + его окно сервиса)"
                     if ru else
                     "Decision: not a call (need: a call-app window + microphone signal, or the mic holder owning its call-app window)")
    return chr(10).join(lines)


def detect(cfg):
    """(приложение, заголовки окон сервиса) или (None, [])."""
    call = snapshot(cfg)["call"]
    return call if call else (None, [])


def default_device_names():
    """Имена устройств по умолчанию (микрофон, loopback) — по свежему экземпляру PortAudio (старый кэширует список)."""
    import pyaudiowpatch as pyaudio
    pa = pyaudio.PyAudio()
    try:
        wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
        return (pa.get_device_info_by_index(wasapi["defaultInputDevice"])["name"], pa.get_default_wasapi_loopback()["name"])
    finally:
        pa.terminate()


# ---------- запись ----------
class Track:
    """Один поток PortAudio -> WAV. Loopback не шлёт данные в тишине, поэтому недостающее добиваем нулями по часам.
    Следит за уровнем звука для диагностики."""

    def __init__(self, pa, dev, path, sound_fn=None, fmt=None, lead_seconds=0.0):
        import pyaudiowpatch as pyaudio
        self.name = dev["name"]
        self.sound_fn = sound_fn or has_sound
        # Формат потока. Лупбэк открываем в paFloat32: WASAPI отдаёт данные без конвертации,
        # и если микс-формат устройства не 16-бит (здесь 24-бит), чтение сырых байтов как int16
        # даёт шум в тишине и искажённый звук. paFloat32 — родной микс-формат WASAPI.
        self.fmt = fmt or pyaudio.paInt16
        self.rate, self.ch = int(dev["defaultSampleRate"]), dev["maxInputChannels"]
        self.wav = wave.open(str(path), "wb")
        self.wav.setnchannels(self.ch), self.wav.setsampwidth(2), self.wav.setframerate(self.rate)
        self.written, self.t0, self.lock = 0, time.monotonic(), threading.Lock()
        self.level, self.last_cb, self.last_sound = 0.0, 0.0, self.t0
        self.ring = collections.deque()  # (время, int16-массив): последние ~20 с для распознавания приветствия
        self.lead_frames = 0
        if lead_seconds > 0:
            # трек переоткрыт посреди записи: забиваем нулями от начала сессии, чтобы все
            # system*.wav остались выровнены по времени (process.prepare_audio клеит по позиции).
            # Кусками по ~1 МБ: разовый bytes на длинную сессию — гигабайты в памяти.
            self.lead_frames = int(lead_seconds * self.rate)
            block = max(1, self.rate) * self.ch * 2  # ~1 секунда на блок
            zeros = b"\x00" * block
            left = self.lead_frames
            with self.lock:
                while left > 0:
                    n = min(left, self.rate)
                    self.wav.writeframes(zeros[:n * self.ch * 2])
                    left -= n
                self.written = self.lead_frames
        self.stream = pa.open(format=self.fmt, channels=self.ch, rate=self.rate, input=True,
                              input_device_index=dev["index"], frames_per_buffer=1024, stream_callback=self._cb)

    def _pad(self, upto):
        gap = upto - self.written
        if gap > 0:
            self.wav.writeframes(b"\x00" * gap * self.ch * 2)
            self.written += gap

    def _cb(self, data, frames, t, status):
        import pyaudiowpatch as pyaudio
        now = time.monotonic()
        if self.fmt == pyaudio.paFloat32 and data:
            x = np.clip(np.frombuffer(data, dtype=np.float32), -1.0, 1.0)
            data = (x * 32767).astype(np.int16).tobytes()  # в WAV и анализ — int16
        samples = np.frombuffer(data, dtype=np.int16) if data else np.zeros(0, dtype=np.int16)
        peak = float(np.abs(samples).max()) / 32768.0 if len(samples) else 0.0
        self.level, self.last_cb = max(peak, self.level * 0.85), now
        if self.sound_fn(samples):
            self.last_sound = now
        self.ring.append((now, samples.copy()))
        while self.ring and now - self.ring[0][0] > RING_SECONDS:
            self.ring.popleft()
        with self.lock:
            if self.wav is not None:
                expected = int((now - self.t0) * self.rate) + self.lead_frames - frames
                if expected - self.written > self.rate * 0.3:
                    self._pad(expected)
                self.wav.writeframes(data)
                self.written += frames
        return (None, pyaudio.paContinue)

    def tail(self, seconds):
        """Последние `seconds` секунд как float32, 16 кГц, моно (для распознавания); пусто, если звука не было."""
        now = time.monotonic()
        chunks = [a for t, a in list(self.ring) if now - t <= seconds]
        if not chunks:
            return np.zeros(0, dtype=np.float32)
        mono = np.concatenate(chunks).reshape(-1, self.ch).mean(axis=1) / 32768.0
        n = int(len(mono) * 16000 / self.rate)
        return np.interp(np.linspace(0, len(mono) - 1, n), np.arange(len(mono)), mono).astype(np.float32) if n else np.zeros(0, dtype=np.float32)

    def current_level(self):
        """0..1 для индикатора; нет данных дольше 0.3 с (loopback в тишине) — 0."""
        return self.level if time.monotonic() - self.last_cb < 0.3 else 0.0

    def close(self):
        self.stream.stop_stream(), self.stream.close()
        with self.lock:
            self._pad(int((time.monotonic() - self.t0) * self.rate) + self.lead_frames)
            self.wav.close()
            self.wav = None


def silence_warnings(now, started, last_sound_mic, last_sound_sys, mic_limit, sys_limit, sys_any_data=True):
    """Чистая логика: коды предупреждений о тишине. Не раньше чем через limit секунд после начала записи.
    sys_any_data=False — системные треки не получили ни одного callback: это «устройство не шлёт данных»
    (system_no_data), а не «шлёт тишину» (system_silent)."""
    warns = []
    if now - started > mic_limit and now - last_sound_mic > mic_limit:
        warns.append("mic_silent")
    if now - started > sys_limit and now - last_sound_sys > sys_limit:
        warns.append("system_no_data" if not sys_any_data else "system_silent")
    return warns


def system_no_data(tracks):
    """True — ни один системный трек так и не получил ни одного callback с начала записи.
    WASAPI loopback в тишине данных не шлёт, а Track._pad добивает файл нулями —
    в самих данных «молчащее устройство» и «не шлющее устройство» неотличимы, различаем по last_cb."""
    return bool(tracks) and all(t.last_cb <= t.t0 for t in tracks)


def norm_endpoint_name(name):
    """Ключ сравнения имён устройств: без суффикса « [loopback]», нижний регистр."""
    return (name or "").lower().replace(" [loopback]", "").strip()


def system_track_name(n):
    """Имя wav-файла n-го системного трека: system.wav, system2.wav, ..."""
    return "system.wav" if n == 0 else f"system{n + 1}.wav"


def missing_loopbacks(dev_names, track_names):
    """Loopback-устройства (имена), для которых нет записывающего трека. Порядок сохранён."""
    have = {norm_endpoint_name(n) for n in track_names}
    return [d for d in dev_names if norm_endpoint_name(d) not in have]


def active_render_endpoints():
    """Имена render-эндпоинтов, в которые сейчас играет хоть одно приложение (активные сессии)."""
    out = []
    for _guid_, name, dev in _endpoints(0):
        try:
            if any(state == 1 and pid for state, pid in _session_list(dev)):
                out.append(name)
        finally:
            _com_release(dev)
    return out


def capture_log(msg):
    """Файл-лог захвата capture.log в data_dir (формат recorder.log: время + сообщение).
    Открытие loopback раньше молча проглатывало исключения — без лога инцидент не диагностировать."""
    try:
        with open(settings.data_dir() / "capture.log", "a", encoding="utf-8") as f:
            f.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")
    except Exception:
        pass


def open_system_tracks(pa, folder, endpoint_name=None, attempts=3, pause=1.5):
    """Открыть loopback-треки системного звука (со всех активных выходов, см. loopback_devices).
    USB-гарнитура может не успеть появиться в перечислении или не открыться на момент старта
    записи — поэтому ретраи: если не нашлось ни одного устройства или хоть одно не открылось,
    повторяем до attempts раз с паузой pause секунд.
    Возвращает (треки, [(имя устройства, текст исключения)]): частичный успех с последней попытки
    тоже возвращается, полный провал — пустой список треков и все ошибки."""
    import pyaudiowpatch as pyaudio
    tracks, errs = [], []
    for attempt in range(1, attempts + 1):
        for t in tracks:  # незакрытые треки прошлой попытки: файлы будут перезаписаны заново
            try:
                t.close()
            except Exception:
                pass
        tracks, errs = [], []
        try:
            devs = loopback_devices(pa, endpoint_name)
        except Exception as e:
            capture_log(f"loopback enumerate failed: {e!r}")
            devs = []
        if not devs:
            try:
                devs = [pa.get_default_wasapi_loopback()]
            except Exception as e:
                capture_log(f"default loopback failed: {e!r}")
                devs = []
        if not devs:
            capture_log(f"no loopback devices found (attempt {attempt}/{attempts})")
        for n, dev in enumerate(devs):
            try:
                # лупбэк — в paFloat32 (см. комментарий в Track), иначе WASAPI отдаёт сырьё
                # микс-формата (24-бит) без конвертации, и файл получается шумом вместо звука
                tracks.append(Track(pa, dev, folder / system_track_name(n), sound_fn=is_alive, fmt=pyaudio.paFloat32))
            except Exception as e:
                errs.append((dev.get("name", "?"), repr(e)))
                capture_log(f"loopback open failed (attempt {attempt}/{attempts}): "
                            f"{dev.get('name', '?')}: {e!r}")
        if tracks and not errs:
            return tracks, errs
        if attempt < attempts:
            time.sleep(pause)
    return tracks, errs


def loopback_device_for(pa, endpoint_name):
    """PortAudio-устройство loopback по имени render-эндпоинта («Динамики (HS-220)»).
    None — такого устройства нет."""
    if not endpoint_name:
        return None
    target = endpoint_name.lower().replace(" [loopback]", "").strip()
    for i in range(pa.get_device_count()):
        d = pa.get_device_info_by_index(i)
        if not d.get("isLoopbackDevice"):
            continue
        name = d["name"].lower().replace(" [loopback]", "").strip()
        if name == target:
            return d
    return None


def loopback_devices(pa, endpoint_name=None):
    """Список loopback-устройств для записи системного звука.
    Первым идёт устройство, в которое реально играет приложение звонка (если нашли),
    дальше — остальные активные выходы: приложение может выводить звук не в тот порт,
    и тогда loopback одного устройства молчит (проверено на этой машине)."""
    devs = []
    for i in range(pa.get_device_count()):
        d = pa.get_device_info_by_index(i)
        if d.get("isLoopbackDevice"):
            devs.append(d)
    if endpoint_name:
        first = loopback_device_for(pa, endpoint_name)
        if first:
            devs = [first] + [d for d in devs if d["index"] != first["index"]]
    return devs


# Переоткрытие системных треков: не чаще раза в 10 минут и не больше 3 за сессию,
# иначе эпизод system_silent на обычной паузе встречи зацикливает перестройки
# (после успешного rebuild свежие треки снова молчат 2 минуты — и код вспыхивает заново).
REBUILD_COOLDOWN = 600
REBUILD_MAX = 3


class Session:
    def __init__(self, folder, meta, manual=False, call_exe=None):
        import pyaudiowpatch as pyaudio
        self.folder, self.meta, self.started, self.manual = folder, meta, time.monotonic(), manual
        self.call_key = None  # приложение звонка: когда оно отпустит микрофон — стоп
        self.call_identity = None  # type: object  # идентификатор звонка (приложение + окна)
        self.call_exe = None  # type: object  # путь к exe приложения звонка
        self.pending, self.deadline = False, None  # ждём приветствия: пока pending, запись временная
        self._extra_pa = []  # PyAudio-инстансы дооткрытых треков (ensure_system_tracks)
        folder.mkdir(parents=True, exist_ok=True)
        self.pa = pyaudio.PyAudio()
        try:
            wasapi = self.pa.get_host_api_info_by_type(pyaudio.paWASAPI)
            mic = self.pa.get_device_info_by_index(wasapi["defaultInputDevice"])
            endpoint = render_endpoint_for_exe(call_exe) if call_exe else None
            self.output_endpoint = endpoint
            # Для предупреждений «микрофон/системный звук молчат» считаем устройство живым
            # по фоновому уровню (is_alive), иначе тихая гарнитура даёт ложную тревогу.
            self.mic = Track(self.pa, mic, folder / "mic.wav", sound_fn=is_alive)
            # Системный звук пишем со всех активных выходов: приложение может играть не в тот порт,
            # и loopback одного устройства молчит (проверено: звук в порт 44100 не слышен в loopback 48000).
            # Открытие с ретраями и логом: раньше неудача молча проглатывалась, и трек просто не создавался.
            tracks, errs = open_system_tracks(self.pa, folder, endpoint)
            if not tracks:
                detail = "; ".join(f"{name}: {e}" for name, e in errs) or "loopback-устройства не найдены"
                raise RuntimeError(f"не удалось открыть loopback устройства: {detail}")
            self.system_tracks = tracks
            self.system = tracks[0]
            self.tracks = [self.mic] + tracks
            self._sys_files = len(tracks)  # счётчик созданных system*.wav: имена не переиспользуются после rebuild
            self._rebuild_last, self._rebuild_count = 0.0, 0  # защита от цикла перестроек (см. rebuild)
        except Exception:
            self.pa.terminate()
            raise

    def levels(self):
        return self.mic.current_level(), max((t.current_level() for t in self.system_tracks), default=0.0)

    def ensure_system_tracks(self, call_exe=None):
        """Дооткрыть системные треки (app вызывает раз в ~10 с во время записи):
        выход, в который сейчас играет приложение звонка, и loopback-устройства, которых
        не было на старте (наушники подключили после начала записи). Перечисление через
        свежий PyAudio — старый инстанс кэширует список устройств и новых не видит.
        Возвращает имена новых треков; новые треки попадают в system_tracks/tracks
        и в итоговую обработку (system2.wav, system3.wav, ...)."""
        try:
            endpoint = render_endpoint_for_exe(call_exe) if call_exe else None
        except Exception as e:
            capture_log(f"render_endpoint_for_exe({call_exe!r}) failed: {e!r}")
            endpoint = None
        pa = None
        try:
            import pyaudiowpatch as pyaudio
            pa = pyaudio.PyAudio()
            devs = loopback_devices(pa, endpoint)
        except Exception as e:
            capture_log(f"loopback re-enumerate failed: {e!r}")
            if pa is not None:
                try:
                    pa.terminate()
                except Exception:
                    pass
            return []
        missing = missing_loopbacks([d["name"] for d in devs], [t.name for t in self.system_tracks])
        if not missing:
            pa.terminate()
            return []
        by_name = {d["name"]: d for d in devs}
        opened = []
        for name in missing:
            idx = self._sys_files
            self._sys_files += 1
            try:
                # лупбэк — в paFloat32 (см. комментарий в Track); трек открыт посреди сессии —
                # lead-забивка нулями от начала, иначе prepare_audio сместит его звук к позиции 0
                track = Track(pa, by_name[name], self.folder / system_track_name(idx), sound_fn=is_alive,
                              fmt=pyaudio.paFloat32, lead_seconds=time.monotonic() - self.started)
            except Exception as e:
                capture_log(f"loopback reopen failed: {name}: {e!r}")
                continue
            self.system_tracks.append(track)
            self.tracks.append(track)
            opened.append(track.name)
            capture_log(f"loopback reopened: {name} -> {system_track_name(idx)}")
        if opened:
            self._extra_pa.append(pa)  # стримы живут на этом PyAudio — закроем вместе с сессией
        else:
            pa.terminate()
        return opened

    def rebuild_silent_system_tracks(self, silent_seconds=120):
        """Переоткрыть системные треки, когда ни один не слышал звука дольше silent_seconds
        (эпизод system_silent). При активации связи гарнитура может сменить микс-режим
        (частоту/профиль) без пересоздания эндпоинта: loopback, открытый до звонка, продолжает
        слать нули, а дооткрытие по имени (ensure_system_tracks) не срабатывает — имя то же.
        Проверено 16.12.2026: Zoom в Chrome, «Динамики (HS-220)», device_changed + system_silent,
        capture.log пуст; свежий loopback того же эндпоинта звук слышит.
        Ограничения: не чаще REBUILD_COOLDOWN и не больше REBUILD_MAX за сессию — после
        перестройки треки снова молчат 2 минуты, и без лимитов эпизод зацикливает rebuild
        на любой тихой паузе встречи (ревью 16.12.2026: 29 перестроек/час на симуляции).
        Частичная глухота (оглох один выход, второй слышит) не лечится сознательно: отличить
        «оглох» от «тихая пауза» по одним колбэкам ненадёжно.
        Старый файл остаётся до момента закрытия, новый пишется в очередной systemN.wav с
        забивкой нулями от начала сессии (lead_seconds у Track) — склейка в prepare_audio
        остаётся выровненной. Возвращает список «эндпоинт -> файл»; пусто — ничего не переоткрыто."""
        now = time.monotonic()
        if not self.system_tracks or min(now - t.last_sound for t in self.system_tracks) < silent_seconds:
            return []
        if now - self._rebuild_last < REBUILD_COOLDOWN or self._rebuild_count >= REBUILD_MAX:
            return []
        self._rebuild_last = now
        import pyaudiowpatch as pyaudio
        pa = pyaudio.PyAudio()
        by_name = {}
        try:
            for i in range(pa.get_device_count()):
                d = pa.get_device_info_by_index(i)
                if d.get("isLoopbackDevice"):
                    by_name.setdefault(norm_endpoint_name(d["name"]), d)
        except Exception as e:
            capture_log(f"system track rebuild enumerate failed: {e!r}")
            pa.terminate()
            return []
        lead = now - self.started
        new_tracks, replaced, opened = [], [], []
        for old in self.system_tracks:
            dev = by_name.get(norm_endpoint_name(old.name))
            if dev is None:
                continue  # эндпоинт исчез: его подберёт ensure_system_tracks, если вернётся
            idx = self._sys_files
            self._sys_files += 1
            try:
                # лупбэк — в paFloat32 (см. комментарий в Track)
                t = Track(pa, dev, self.folder / system_track_name(idx), sound_fn=is_alive,
                          fmt=pyaudio.paFloat32, lead_seconds=lead)
            except Exception as e:
                capture_log(f"system track rebuild failed: {old.name}: {e!r}")
                continue
            new_tracks.append(t)
            replaced.append(old)
            opened.append(f"{old.name} -> {system_track_name(idx)}")
        if not new_tracks:
            pa.terminate()
            return []
        kept = []
        for old in self.system_tracks:
            if old not in replaced:
                kept.append(old)
                continue
            try:
                old.close()
            except Exception as e:
                # стрим жив: не выбрасываем из списков, иначе stop() его не закроет,
                # а wave-читалки увидят незаплатанный заголовок
                capture_log(f"system track rebuild close failed (kept): {old.name}: {e!r}")
                kept.append(old)
        self.system_tracks = new_tracks + kept
        self.tracks = [self.mic] + self.system_tracks
        self.system = self.system_tracks[0]
        self._extra_pa.append(pa)  # стримы живут на этом PyAudio — закроем вместе с сессией
        self._rebuild_count += 1
        for line in opened:
            capture_log(f"system track rebuilt: {line}")
        return opened

    def check(self, mic_limit=60, sys_limit=120, devices=False):
        """Коды текущих проблем: mic_silent, system_silent, system_no_data, stream_stopped,
        (device_changed — только при devices=True)."""
        now = time.monotonic()
        sys_sound = max((t.last_sound for t in self.system_tracks), default=self.system.last_sound)
        warns = silence_warnings(now, self.started, self.mic.last_sound, sys_sound, mic_limit, sys_limit,
                                 sys_any_data=not system_no_data(self.system_tracks))
        if not all(t.stream.is_active() for t in self.tracks):
            warns.append("stream_stopped")
        if devices:
            try:
                mic_name, _loop = default_device_names()
                # Системный канал пишется с нескольких выходов — сравниваем набор играющих
                # сейчас эндпоинтов с набором записываемых треков: не покрытый треком выход
                # означает, что запись отстала от устройств (и подтянется ensure_system_tracks).
                if mic_name != self.mic.name or missing_loopbacks(
                        active_render_endpoints(), [t.name for t in self.system_tracks]):
                    warns.append("device_changed")
            except Exception:
                pass
        return warns

    def stop(self):
        for t in self.tracks:
            try:
                t.close()
            except Exception:
                pass
        for pa in self._extra_pa:
            try:
                pa.terminate()
            except Exception:
                pass
        self.pa.terminate()
        return time.monotonic() - self.started
