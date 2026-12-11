"""Kalıcı çalışan görevleri yeniden bulan sınırlı arka plan yürütücüsü."""
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from fastapi import HTTPException
from project_agent import advance

log = logging.getLogger("LuminaProjectWorker")


class ProjectWorker:
    def __init__(self, repository, model):
        self.repository = repository
        self.model = model
        self.stop_event = threading.Event()
        self.wakeup = threading.Event()
        self.thread = None

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._loop, name="lumina-projects", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.wakeup.set()
        if self.thread:
            self.thread.join(timeout=3)

    def notify(self):
        self.wakeup.set()

    def _step(self, uid, pid):
        try:
            repo = self.repository()
            p = repo.access(uid,pid)
            a = p["agent"]
            if a and a["status"]=="running" and (not a["lease"] or a["until"]<=time.time()):
                advance(repo,uid,pid,a["id"],p["rev"],self.model)
        except HTTPException as exc:
            if exc.status_code not in (404,409):
                log.warning("Proje adımı tamamlanamadı (HTTP %s).",exc.status_code)
        except Exception as exc:
            log.warning("Proje adımı kaydedilemedi (%s).",type(exc).__name__)
        finally:
            self.notify()

    def _loop(self):
        pending = {}
        pool = ThreadPoolExecutor(max_workers=2,thread_name_prefix="lumina-step")
        try:
            while not self.stop_event.is_set():
                self.wakeup.clear()
                pending = {key:f for key,f in pending.items() if not f.done()}
                if len(pending)<2:
                    try:
                        for key in self.repository().runnable():
                            if key not in pending:
                                pending[key] = pool.submit(self._step,*key)
                            if len(pending)>=2:
                                break
                    except Exception as exc:
                        log.warning("Görev sırası okunamadı (%s).",type(exc).__name__)
                self.wakeup.wait(15)
        finally:
            pool.shutdown(wait=False,cancel_futures=True)

