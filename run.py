"""Точка входа: python run.py (и для PyInstaller)."""
import traceback


def _main():
    from meeting_recorder.app import main

    main()


if __name__ == "__main__":
    try:
        _main()
    except SystemExit:
        raise
    except BaseException:
        try:  # в windowed-сборке stderr нет: падение читаем из crash.log
            from meeting_recorder import settings

            (settings.data_dir() / "crash.log").write_text(traceback.format_exc(), encoding="utf-8")
        except Exception:
            pass
        raise
