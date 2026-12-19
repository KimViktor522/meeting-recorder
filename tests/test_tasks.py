"""Тесты модуля задач (Google Tasks): разбор протокола, «мои», сроки, API на mock-сервере, конвейер. python tests/test_tasks.py"""
import datetime as dt
import http.server
import json
import os
import pathlib
import sys
import tempfile
import threading
import urllib.parse

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["MR_HOME"] = tempfile.mkdtemp(prefix="mr_tasks_")  # свой каталог данных, чужой конфиг не трогаем
os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"  # mock-сервер — мимо системного прокси

from meeting_recorder import tasks  # noqa: E402

TODAY = dt.date(2026, 12, 14)

# ---------- разбор раздела «Задачи» ----------
MD = """---
date: 2026-12-14
---
# Протокол: Синк

## Тема
Обсуждение годовых отчётов

## Участники
- Я, Петя

## Итоги
- обсудили

## Решения
- делать [12:34](audio.m4a#t=754)

## Задачи
| Задача | Ответственный | Срок | Источник |
| --- | --- | --- | --- |
| Отправить отчёт ⚠ нет источника | Виктор | 15.01 | [03:10] |
| **Позвонить заказчику** | Я | завтра | [05:00] [05:20] |
| Обновить модель | Петя | не указан | [07:02] |
| Уточнить бюджет (уточнить) | Не указан | до 20.12.2026 | [08:00] |

## Открытые вопросы
- нет
"""
items = tasks.parse(MD)
assert len(items) == 4, items
assert items[0] == {"title": "Отправить отчёт", "owner": "Виктор", "due": "15.01", "source": "[03:10]"}, items[0]
assert items[1]["title"] == "Позвонить заказчику" and items[1]["owner"] == "Я" and items[1]["due"] == "завтра"
assert items[1]["source"] == "[05:00]"  # первое время из ячейки
assert items[2]["owner"] == "Петя" and items[2]["due"] == "не указан"
assert items[3]["due"] == "до 20.12.2026" and "нет источника" not in items[3]["title"]

# раздел без таблицы — маркированный список; «нет» — пустой раздел; раздела нет вовсе
assert tasks.parse("## Задачи\n- Проверить сборку [09:00]\n1) Позвонить\n")[0] == {"title": "Проверить сборку", "owner": "", "due": "", "source": "[09:00]"}
assert tasks.parse("## Задачи\nнет\n") == []
assert tasks.parse("## Итоги\n- что-то\n") == []
en = tasks.parse("## Action items\n| Task | Owner | Due | Source |\n| --- | --- | --- | --- |\n| Ship it | Me | tomorrow | [01:00] |\n")
assert en[0]["title"] == "Ship it" and en[0]["source"] == "[01:00]"

# ---------- тема встречи из протокола ----------
assert tasks.parse_topic(MD) == "Обсуждение годовых отчётов"
assert tasks.parse_topic("## Тема: Внедрение графика отпусков\n") == "Внедрение графика отпусков"  # текст на строке заголовка
assert tasks.parse_topic("## Topic\nQuarterly sync\n") == "Quarterly sync"
md_no_topic = MD.split("## Тема\nОбсуждение годовых отчётов\n\n", 1)[0] + MD.split("## Тема\nОбсуждение годовых отчётов\n\n", 1)[1]
assert tasks.parse_topic(md_no_topic) == "обсудили"  # раздела нет — первая строка «Итогов»
assert tasks.parse_topic("## Итоги\n- обсудили [12:00](audio.m4a#t=720)\n") == "обсудили"  # ссылка-таймкод снята
assert tasks.parse_topic("## Итоги\nнет\n") == ""
assert tasks.parse_topic("## Задачи\n| a | b |\n") == ""
assert tasks.parse_topic("") == ""

# ---------- сроки ----------
assert tasks.parse_due("завтра", TODAY) == "2026-12-15"
assert tasks.parse_due("послезавтра", TODAY) == "2026-12-16"
assert tasks.parse_due("Сегодня", TODAY) == "2026-12-14"
assert tasks.parse_due("tomorrow", TODAY) == "2026-12-15"
assert tasks.parse_due("15.01", TODAY) == "2027-01-15"  # уже прошло в этом году — на следующий год
assert tasks.parse_due("31.12", TODAY) == "2026-12-31"
assert tasks.parse_due("10.01.2027", TODAY) == "2027-01-10"
assert tasks.parse_due("15/1/27", TODAY) == "2027-01-15"
assert tasks.parse_due("2027-01-15", TODAY) == "2027-01-15"
assert tasks.parse_due("15 января 2027", TODAY) == "2027-01-15"
assert tasks.parse_due("января 15", TODAY) == "2027-01-15"
assert tasks.parse_due("до 20.12.2026", TODAY) == "2026-12-20"
assert tasks.parse_due("не указан", TODAY) == ""
assert tasks.parse_due("", TODAY) == ""
assert tasks.parse_due("до пятницы", TODAY) == ""  # дни недели не распознаём — без срока
assert tasks.parse_due("32.13", TODAY) == ""

# ---------- «мои» ----------
c = {"my_names": ["Я", "Виктор", "Ким Виктор"]}
mine = tasks.mine(items, c)
assert [i["title"] for i in mine] == ["Отправить отчёт", "Позвонить заказчику"], mine
assert tasks.mine([{"title": "x", "owner": ""}], c) == []
assert tasks.mine([{"title": "x", "owner": "Виктор (уточнить)"}], c)  # подстрока
assert tasks.mine([{"title": "x", "owner": "Петя"}], {**c, "include_unassigned": True}) == []
assert tasks.mine([{"title": "x", "owner": "не указан"}], {**c, "include_unassigned": True})
assert tasks.mine([{"title": "x", "owner": "Я"}], {"my_names": []}) == []  # имена не заданы — ничего

# ---------- Google Tasks API на mock-сервере ----------
seen = []


class H(http.server.BaseHTTPRequestHandler):
    def _json(self, out, code=200):
        data = json.dumps(out).encode()
        self.send_response(code), self.send_header("Content-Length", str(len(data))), self.end_headers(), self.wfile.write(data)

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"] or 0))
        if self.path == "/token":  # OAuth отвечает form-urlencoded, не JSON
            body = {k: v[0] for k, v in urllib.parse.parse_qs(raw.decode()).items()}
            seen.append(("POST", self.path, self.headers.get("Authorization"), body))
            assert body["refresh_token"] == "S" and body["client_secret"] == "S" and body["grant_type"] == "refresh_token"
            self._json({"access_token": "AT"})
            return
        body = json.loads(raw)
        seen.append(("POST", self.path, self.headers.get("Authorization"), body))
        if "/lists/" in self.path:
            self._json({"id": "task123", "title": body["title"]})
        else:
            self._json({}, 404)

    def do_GET(self):
        seen.append(("GET", self.path, self.headers.get("Authorization"), None))
        assert self.headers.get("Authorization") == "Bearer AT"
        self._json({"items": [{"id": "L1", "title": "Первоочередные действия"}, {"id": "L2", "title": "Перво очередные Работа"}]})

    def log_message(self, *a):
        pass


srv = http.server.HTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
tasks.TOKEN_URL = f"http://127.0.0.1:{srv.server_port}/token"
tasks.API = f"http://127.0.0.1:{srv.server_port}"
tc = {"g_client_id": "CID", "g_secret_enc": "ENC", "g_refresh_enc": "ENC"}
orig_unprotect = __import__("meeting_recorder.settings", fromlist=["unprotect"]).unprotect
import meeting_recorder.settings as settings  # noqa: E402
settings.unprotect = lambda blob: {"ENC": "S"}[blob]  # DPAPI не трогаем: подменяем расшифровку
ls = tasks.lists(tc)
assert [l["id"] for l in ls] == ["L1", "L2"]
assert tasks.pick_list(ls, "Перво очередные Работа") == "L2"
assert tasks.pick_list(ls, "нет такого") == "L1"  # не нашли — первый список
assert tasks.pick_list([], "") is None
token = tasks._refresh(tc)
assert token == "AT"
tid = tasks.create(token, "L1", {"title": "Задача", "due": "15.01"}, "notes")
assert tid == "task123"
body = seen[-1][3]
assert seen[-1][1] == "/lists/L1/tasks" and body["title"] == "Задача" and body["notes"] == "notes"
assert body["due"] == "2027-01-15T00:00:00Z"  # 15.01 без года — ближайшее будущее
assert "due" not in tasks.create(token, "L1", {"title": "x", "due": "до пятницы"}, "n")

# ---------- конвейер: sync/create_state на папке встречи ----------
out = pathlib.Path(tempfile.mkdtemp(prefix="mr_tasks_out_"))
folder = out / "2026-12-14_sync"
folder.mkdir()
(folder / "meta.json").write_text(json.dumps({"title": "Синк", "start": "2026-12-14T10:00:00", "project": "Alpha"}), encoding="utf-8")
(folder / "protocol.md").write_text(MD, encoding="utf-8")
cfg = {"tasks": {"enabled": True, "mode": "review", "my_names": ["Я", "Виктор"], "include_unassigned": False,
                 "list_title": "", "g_client_id": "", "g_secret_enc": "", "g_refresh_enc": ""}}

# review: задачи ждут в очереди
tasks.sync(folder, cfg, "ru")
st = tasks.load_state(folder)
assert [i["title"] for i in st["items"]] == ["Отправить отчёт", "Позвонить заказчику"], st
assert all(i["status"] == "pending" for i in st["items"])
assert str(folder) in tasks._pending_file().read_text(encoding="utf-8")
assert tasks.pending_folders() == [folder]

# review: создание только выбранных (индекс 1); без кредов — ошибка, задача остаётся
ok, fail = tasks.create_state(folder, tasks.load_state(folder), cfg, "ru", only={1})
assert ok == 0 and fail == 1 and tasks.load_state(folder)["items"][1]["status"] == "pending"

# auto с рабочим мок-сервером: обе создаются, повторный sync не дублирует
tc_full = {"enabled": True, "mode": "auto", "my_names": ["Я", "Виктор"], "include_unassigned": False,
           "list_title": "Первоочередные действия", "g_client_id": "CID", "g_secret_enc": "ENC", "g_refresh_enc": "ENC"}
cfg2 = {"tasks": dict(tc_full)}
n_calls = len(seen)
tasks.sync(folder, cfg2, "ru")
st = tasks.load_state(folder)
assert [i["status"] for i in st["items"]] == ["created", "created"], st
assert all(i["task_id"] == "task123" and i["list_id"] == "L1" for i in st["items"])
notes = [c3[3]["notes"] for c3 in seen if c3[0] == "POST" and "/lists/" in c3[1]]
assert "Синк" in notes[-1] and "Alpha" in notes[-1] and str(folder / "protocol.md") in notes[-1]
assert "2026-12-14 10:00" in notes[-1] and "Тема: Обсуждение годовых отчётов" in notes[-1], notes[-1]  # время и тема встречи
assert str(folder) not in tasks._pending_file().read_text(encoding="utf-8")  # очередь пуста
created_before = len([c3 for c3 in seen if c3[0] == "POST" and "/lists/" in c3[1]])
tasks.sync(folder, cfg2, "ru")  # повторная обработка той же встречи
assert len([c3 for c3 in seen if c3[0] == "POST" and "/lists/" in c3[1]]) == created_before  # дубликатов нет
assert tasks.load_state(folder)["items"][0]["status"] == "created"

# созданные/пропущенные (по названию) не пересоздаются
created_before = len([c3 for c3 in seen if c3[0] == "POST" and "/lists/" in c3[1]])
st2 = {"lang": "ru", "items": [{"title": "Отправить отчёт", "owner": "Виктор", "due": "15.01", "source": "[03:10]", "status": "created", "task_id": "T1", "list_id": "L1"},
                               {"title": "Позвонить заказчику", "owner": "Я", "due": "завтра", "source": "[05:00]", "status": "skipped"}]}
tasks.save_state(folder, st2)
tasks.sync(folder, cfg2, "ru")
st3 = tasks.load_state(folder)
assert st3["items"][0]["status"] == "created" and st3["items"][0]["task_id"] == "T1", st3
assert st3["items"][1]["status"] == "skipped"
assert len([c3 for c3 in seen if c3[0] == "POST" and "/lists/" in c3[1]]) == created_before  # дубликатов нет

# отключено — ничего не делаем
tasks._pending_file().write_text("", encoding="utf-8")
(folder / "tasks_state.json").unlink()
tasks.sync(folder, {"tasks": {**tc_full, "enabled": False}}, "ru")
assert not (folder / "tasks_state.json").exists()

settings.unprotect = orig_unprotect  # подмена расшифровки больше не нужна
srv.shutdown()
print("test_tasks OK")
