"""Фоновое обновление: сбор из Telegram, анализ и прогноз. Запускается по расписанию и по кнопке."""
import threading
import traceback
from datetime import timedelta

from . import analysis, collector, config, db, llm, trends


class Updater:
    def __init__(self):
        self._wake = threading.Event()
        self.state = {
            "running": False,
            "stage": "",
            "done": 0,
            "total": 0,
            "started_at": None,
            "finished_at": None,
            "next_at": None,
            "warning": None,
            "error": None,
        }
        con = db.connect()
        self.state["finished_at"] = db.get_meta(con, "last_update")
        self.state["warning"] = db.get_meta(con, "last_warning")
        con.close()

    @property
    def interval(self):
        return config.UPDATE_INTERVAL_MIN * 60 if config.UPDATE_INTERVAL_MIN > 0 else None

    def start(self):
        threading.Thread(target=self._loop, name="updater", daemon=True).start()

    def trigger(self):
        if self.state["running"]:
            return False
        self._wake.set()
        return True

    def _loop(self):
        if self.interval is None:
            self._wake.wait()
        while True:
            self._wake.clear()
            self.run()
            if self.interval:
                self.state["next_at"] = db.to_str(db.utcnow() + timedelta(seconds=self.interval))
            self._wake.wait(timeout=self.interval)

    def _progress(self, stage, done=0, total=0):
        self.state.update(stage=stage, done=done, total=total)

    def run(self):
        s = self.state
        s.update(running=True, started_at=db.to_str(db.utcnow()), stage="Подготовка",
                 done=0, total=0, warning=None, error=None)
        try:
            try:
                collector.collect(self._progress)
            except collector.CollectorError as exc:
                s["warning"] = str(exc)
            llm.reset()
            con = db.connect()
            try:
                llm.purge_foreign(con)
                analysis.run(con, self._progress)
                trends.run(con, self._progress)
                db.set_meta(con, "last_update", db.to_str(db.utcnow()))
                db.set_meta(con, "last_warning", s["warning"])
                con.commit()
            finally:
                con.close()
        except Exception as exc:
            s["error"] = f"{type(exc).__name__}: {exc}"
            traceback.print_exc()
        finally:
            s.update(running=False, stage="", finished_at=db.to_str(db.utcnow()))
