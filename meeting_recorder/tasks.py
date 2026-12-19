"""Мои задачи из протокола -> Google Tasks: разбор раздела «Задачи», отбор «своих», создание через Tasks API (refresh-токен OAuth).

Состояние задач — tasks_state.json в папке встречи (статусы: pending/created/skipped), очередь папок —
pending_tasks.txt в каталоге данных. В режиме «review» задачи ждут пользователя на вкладке «Задачи»,
в режиме «auto» создаются сразу после протокола; сбой остаётся в очереди и повторяется через --retry.
"""
import datetime as dt
import json
import pathlib
import re
import urllib.parse
import urllib.request

from . import settings

TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://tasks.googleapis.com/tasks/v1"
REF = re.compile(r"\[(\d{1,3}:\d{2})\]")  # источник из транскрипта
SECTION = re.compile(r"^#{1,6}\s*(задач|action items).*$", re.I | re.M)
SEP_ROW = re.compile(r"^[-:\s]*$")
NO_OWNER = ("", "не указан", "нет", "none", "-", "n/a", "not specified", "не назначен", "уточняется")
MONTHS = {"янв": 1, "февр": 2, "мар": 3, "апр": 4, "ма": 5, "июн": 6, "июл": 7, "авг": 8, "сент": 9, "окт": 10, "нояб": 11, "дек": 12}
NOTES = {"ru": "Из встречи «{title}» {when}\n{topic_line}Проект: {project}\nИсточник: {source}\nПротокол: {path}",
         "en": "From meeting “{title}” {when}\n{topic_line}Project: {project}\nSource: {source}\nMinutes: {path}"}
TOPIC_HEAD = re.compile(r"^#{1,6}\s*(?:тема|topic)\b[ \t]*:?[ \t]*(.*)$", re.I | re.M)
SUMMARY_HEAD = re.compile(r"^#{1,6}\s*(?:итоги|summary)\s*$", re.I | re.M)


def _log(msg):
    with open(settings.data_dir() / "tasks.log", "a", encoding="utf-8") as f:
        f.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")


# ---------- разбор протокола ----------
def parse(md):
    """Раздел «Задачи» протокола -> [{title, owner, due, source}].
    Источники — таблица «| Задача | Ответственный | Срок | Источник |» (или список «- …»)."""
    m = SECTION.search(md)
    if not m:
        return []
    body = md[m.end():]
    nxt = re.search(r"^#{1,6}\s", body, re.M)
    if nxt:
        body = body[:nxt.start()]
    items = []
    for line in body.splitlines():
        s = line.strip()
        if s.startswith("|"):
            cells = [re.sub(r"\s*⚠.*$", "", c).strip() for c in s.strip("|").split("|")]
            if not any(cells) or all(SEP_ROW.fullmatch(c) for c in cells):
                continue  # пустая и разделительная строки
            low = " ".join(cells).lower()
            if ("задача" in low or "task" in low) and ("ответствен" in low or "owner" in low):
                continue  # строка-заголовок
            cells += [""] * (4 - len(cells))
            row = " ".join(cells)
            items.append({"title": _clean(cells[0]), "owner": _clean(cells[1]), "due": cells[2], "source": _src(cells[3], row)})
        elif s.startswith(("- ", "* ")) or re.match(r"\d+[.)]\s", s):
            s = re.sub(r"^([-*]|\d+[.)])\s*", "", s)
            items.append({"title": _clean(REF.sub("", s)), "owner": "", "due": "", "source": _src(s)})
    return [i for i in items if i["title"]]


def _src(*texts):
    m = next((REF.search(t) for t in texts if REF.search(t)), None)
    return m.group(0) if m else ""


def _clean(text):
    return text.strip().strip("*_").strip()


def _md_text(line):
    """Строка протокола -> чистый текст: без буллета, ссылок-таймкодов, предупреждений и markdown-разметки."""
    line = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", line.strip())  # маркер списка
    line = re.sub(r"\[\d{1,3}:\d{2}\]\([^)]+\)", "", line)  # ссылка-таймкод [12:34](audio.m4a#t=..) — убрать
    line = re.sub(r"\[([^\]]*)\]\([^)]+\)", r"\1", line)  # обычная [текст](ссылка) -> текст
    line = re.sub(r"\s*⚠.*$", "", line)
    return _clean(REF.sub("", line))


def parse_topic(md):
    """Тема встречи из протокола: раздел «Тема»/«Topic» (текст на строке заголовка или первой строкой под ним),
    иначе первая содержательная строка «Итогов»/«Summary». Нет ни того, ни другого — «»."""
    m = TOPIC_HEAD.search(md)
    if m:
        text = m.group(1).strip()
        if not text:
            nxt = re.search(r"^#{1,6}\s", md[m.end():], re.M)
            body = md[m.end():m.end() + nxt.start()] if nxt else md[m.end():]
            text = next((l.strip() for l in body.splitlines() if l.strip()), "")
        if text:
            return _md_text(text)[:120]
    m = SUMMARY_HEAD.search(md)
    if m:
        nxt = re.search(r"^#{1,6}\s", md[m.end():], re.M)
        body = md[m.end():m.end() + nxt.start()] if nxt else md[m.end():]
        for line in body.splitlines():
            t = _md_text(line)
            if t and not re.fullmatch(r"(нет|none)\.?", t, re.I):
                return t[:120]
    return ""


def parse_due(text, today=None):
    """«сегодня/завтра/послезавтра», «15.01», «15.01.2027», «2027-01-15», «15 января», «до 15.01» -> дата ISO; иначе «».
    Год не указан — будущая ближайшая дата (прошедшая в этом году значит на следующий год)."""
    today = today or dt.date.today()
    s = (text or "").strip().lower().replace("ё", "е")
    if not s or s in NO_OWNER:
        return ""
    m = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", s)
    if m:
        return _date(int(m.group(1)), int(m.group(2)), int(m.group(3)), today)
    m = re.search(r"\b(\d{1,2})[.\-/](\d{1,2})(?:[.\-/](\d{2,4}))?", s)
    if m:
        y = m.group(3)
        return _date(today.year if not y else int(y) + (2000 if len(y) == 2 else 0),
                     int(m.group(2)), int(m.group(1)), today, no_year=not y)
    if "послезавтра" in s or "day after tomorrow" in s:
        return (today + dt.timedelta(days=2)).isoformat()
    if "завтра" in s or "tomorrow" in s:
        return (today + dt.timedelta(days=1)).isoformat()
    if "сегодня" in s or "today" in s:
        return today.isoformat()
    m = re.search(r"(\d{1,2})\s+([а-я]+)(?:\s+(\d{4}))?", s)
    if not m:
        m = re.search(r"([а-я]+)\s+(\d{1,2})(?:\s+(\d{4}))?", s)
        num, word, y = (m.group(2), m.group(1), m.group(3)) if m else (None, None, None)
    else:
        num, word, y = m.group(1), m.group(2), m.group(3)
    if num:
        mo = next((v for k, v in MONTHS.items() if (word or "").startswith(k)), None)
        if mo:
            return _date(int(y) if y else today.year, mo, int(num), today, no_year=not y)
    return ""


def _date(y, mo, d, today, no_year=False):
    try:
        date = dt.date(int(y), int(mo), int(d))
    except ValueError:
        return ""
    if no_year and date < today:
        try:
            date = date.replace(year=date.year + 1)
        except ValueError:  # 29.02
            return ""
    return date.isoformat()


def mine(items, cfg):
    """Только мои задачи: owner совпал с одним из имён (короткие имена — точное совпадение,
    длинные — по границе слова в обе стороны). Имена не заданы — ничего."""
    names = [str(n).strip().lower().replace("ё", "е") for n in cfg.get("my_names", []) if str(n).strip()]
    out = []
    for it in items:
        owner = (it.get("owner") or "").strip().lower().replace("ё", "е")
        if owner in NO_OWNER:
            if cfg.get("include_unassigned"):
                out.append(it)
            continue
        if any(_name_hit(owner, n) for n in names):
            out.append(it)
    return out


def _name_hit(owner, name):
    if owner == name:
        return True
    if len(name) < 2 or len(owner) < 2:
        return False  # «я» внутри «петя» — не совпадение
    pat = r"(?<!\w){}(?!\w)"
    return bool(re.search(pat.format(re.escape(name)), owner) or re.search(pat.format(re.escape(owner)), name))


# ---------- Google Tasks API ----------
def _refresh(c):
    data = urllib.parse.urlencode({"client_id": c.get("g_client_id", ""), "client_secret": settings.unprotect(c.get("g_secret_enc", "")),
                                   "refresh_token": settings.unprotect(c.get("g_refresh_enc", "")), "grant_type": "refresh_token"}).encode()
    req = urllib.request.Request(TOKEN_URL, data=data)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))["access_token"]


def _call(method, url, token, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read().decode("utf-8")
    return json.loads(raw) if raw else {}


def lists(c):
    token = _refresh(c)
    return _call("GET", f"{API}/users/@me/lists?maxResults=100", token).get("items", [])


def pick_list(items, title=""):
    t = (title or "").strip().lower()
    return next((l["id"] for l in items if l["title"].strip().lower() == t), items[0]["id"] if items else None)


def _notes(meta, item, folder, lang):
    topic = ""
    p = folder / "protocol.md"
    if p.exists():
        try:
            topic = parse_topic(p.read_text(encoding="utf-8"))
        except OSError:
            pass
    label = "Тема" if lang == "ru" else "Topic"
    topic_line = f"{label}: {topic}\n" if topic else ""
    return NOTES[lang].format(title=meta.get("title", ""), when=(meta.get("start", "") or "")[:16].replace("T", " "),
                              topic_line=topic_line, project=meta.get("project") or "-",
                              source=item.get("source") or "-", path=folder / "protocol.md")


def create(token, list_id, item, notes):
    body = {"title": item["title"], "notes": notes}
    due = parse_due(item.get("due"))
    if due:
        body["due"] = due + "T00:00:00Z"
    return _call("POST", f"{API}/lists/{list_id}/tasks", token, body).get("id", "")


# ---------- состояние и очередь ----------
def _pending_file():
    return settings.data_dir() / "pending_tasks.txt"


def load_state(folder):
    try:
        st = json.loads((folder / "tasks_state.json").read_text(encoding="utf-8"))
        if isinstance(st, dict) and isinstance(st.get("items"), list):
            return st
    except (OSError, ValueError):
        pass
    return {"items": []}


def save_state(folder, st):
    (folder / "tasks_state.json").write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


def index_pending(folder, has_pending):
    """Очередь папок с несозданными задачами (для вкладки «Задачи» и --retry); файл маленький — перезаписываем целиком."""
    try:
        lines = [l.strip() for l in _pending_file().read_text(encoding="utf-8").splitlines() if l.strip()]
    except OSError:
        lines = []
    lines = list(dict.fromkeys(lines))
    p = str(folder)
    if has_pending and p not in lines:
        lines.append(p)
    if not has_pending and p in lines:
        lines.remove(p)
    _pending_file().write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def pending_folders():
    try:
        lines = [l.strip() for l in _pending_file().read_text(encoding="utf-8").splitlines() if l.strip()]
    except OSError:
        return []
    return [pathlib.Path(l) for l in dict.fromkeys(lines) if (pathlib.Path(l) / "tasks_state.json").exists()]


# ---------- конвейер ----------
def sync(folder, cfg, lang):
    """После протокола: извлечь мои задачи, сохранить состояние; в режиме auto — сразу создать. Идемпотентно:
    уже созданные/пропущенные (по названию) при повторном разборе не теряются и повторно не создаются."""
    c = cfg.get("tasks") or {}
    if not c.get("enabled") or not (folder / "protocol.md").exists():
        return
    items = mine(parse((folder / "protocol.md").read_text(encoding="utf-8")), c)
    st = load_state(folder)
    done = {i["title"]: i for i in st["items"] if i.get("status") in ("created", "skipped")}
    for it in items:
        prev = done.get(it["title"])
        if prev:
            it.update(status=prev["status"], task_id=prev.get("task_id", ""), list_id=prev.get("list_id", ""))
        it.setdefault("status", "pending")
    st = {"lang": lang, "items": items}
    save_state(folder, st)
    _log(f"SYNC {folder} mine={len(items)}")
    if c.get("mode", "review") == "auto":
        create_state(folder, st, cfg, lang)
    else:
        index_pending(folder, any(i.get("status") == "pending" for i in items))


def create_state(folder, st, cfg, lang, only=None):
    """Создать ожидающие задачи (или подмножество — индексы в st['items']); обновляет состояние и очередь.
    Возвращает (создано, не_удалось)."""
    c = cfg.get("tasks") or {}
    todo = [i for n, i in enumerate(st["items"]) if i.get("status") == "pending" and (only is None or n in only)]
    try:
        if not todo:
            return 0, 0
        if not (c.get("g_client_id") and settings.unprotect(c.get("g_secret_enc", "")) and settings.unprotect(c.get("g_refresh_enc", ""))):
            raise RuntimeError("Google Tasks credentials are not configured")
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        token = _refresh(c)
        list_id = pick_list(_call("GET", f"{API}/users/@me/lists?maxResults=100", token).get("items", []), c.get("list_title", ""))
        if not list_id:
            raise RuntimeError("no task lists in the account")
        ok = 0
        for it in todo:
            it["task_id"] = create(token, list_id, it, _notes(meta, it, folder, lang))
            it.update(status="created", list_id=list_id, error="")
            ok += 1
        return ok, 0
    except Exception as e:
        for it in todo:
            it["status"], it["error"] = "pending", str(e)[:300]  # остаётся в очереди
        return 0, len(todo) if todo else 1
    finally:
        save_state(folder, st)
        index_pending(folder, any(i.get("status") == "pending" for i in st["items"]))
        _log(f"CREATE {folder} ok={len([i for i in st['items'] if i.get('status') == 'created'])}")
