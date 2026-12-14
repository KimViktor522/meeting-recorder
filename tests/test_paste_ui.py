"""Тесты вставки в поля вкладки «Протокол» и выбора модели (нужен рабочий стол Windows):
python tests/test_paste_ui.py  —  или pytest tests/ (код выполняется при импорте модуля)."""
import os
import pathlib
import sys
import tempfile
import threading

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
os.environ["MR_HOME"] = tempfile.mkdtemp(prefix="mr_paste_")

from meeting_recorder import settings, ui  # noqa: E402

assert settings.PRESETS["zai"] == ("https://api.z.ai/api/paas/v4", "glm-5.3-flash")


class AppStub:
    def __init__(self):
        self.cfg = settings.load()
        self.auto = None

    def autostart_enabled(self):
        return False

    def apply_config(self, cfg, autostart):
        settings.save(cfg)
        self.cfg, self.auto = cfg, autostart

    def log(self, m):
        print("LOG", m)


app = AppStub()
u = ui.UI(app)
u.start()
u.ready.wait(10)
done, err = threading.Event(), []


def scenario():
    try:
        u._open_settings(6)  # вкладка «Протокол»
        w = u.settings_win
        root = u.root
        # 1) <<Paste>> в поле ключа (show="•") меняет StringVar
        root.clipboard_clear()
        root.clipboard_append("sk-paste-42")
        root.update()
        w.p_key_w.event_generate("<<Paste>>")
        root.update()
        assert w.p_key.get() == "sk-paste-42", w.p_key.get()
        # и значение доходит до _protocol_cfg (ключ шифруется DPAPI)
        assert settings.unprotect(w._protocol_cfg()["protocol"]["api_key_enc"]) == "sk-paste-42"
        # 2) явный Ctrl+V тоже работает. Синтетически шлём по VK-коду (как реальная клавиша):
        # event_generate("<Control-v>") на русской раскладке не доставляется (нет keycode для keysym "v")
        w.win.deiconify()
        root.update()
        w.p_key_w.delete(0, "end")
        root.clipboard_clear()
        root.clipboard_append("sk-ctrlv")
        root.update()
        w.p_key_w.focus_force()
        root.update()
        w.p_key_w.event_generate("<Control-KeyPress>", keycode=86, state=0x4)
        root.update()
        assert w.p_key.get() == "sk-ctrlv", w.p_key.get()
        # 3) Ctrl+A выделяет всё (VK_A)
        w.p_key_w.event_generate("<Control-KeyPress>", keycode=65, state=0x4)
        root.update()
        assert w.p_key_w.selection_present()
        # 4) модель: редактируемый combobox, дефолт z.ai и список подсказок
        w.prov.set(w.t("prov_zai"))
        w.on_provider()
        assert str(w.model_cb.cget("state")) == "normal"
        assert w.p_model.get() == "glm-5.3-flash", w.p_model.get()
        assert "glm-4.5-air" in w.model_cb["values"] and "glm-4.5-flash" in w.model_cb["values"]
        w.model_cb.set("glm-4.6")  # выбор из списка
        assert w._protocol_cfg()["protocol"]["model"] == "glm-4.6"
        w.p_model.set("my-own-model")  # ручной ввод
        assert w._protocol_cfg()["protocol"]["model"] == "my-own-model"
        w.win.destroy()
    except Exception:  # noqa: BLE001
        import traceback
        err.append(traceback.format_exc())
    done.set()


u.post(scenario)
assert done.wait(30), "UI завис"
assert not err, err[0]
print("test_paste_ui OK")
