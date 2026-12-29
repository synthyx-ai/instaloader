"""Serial network worker. UI observes persisted transitions and a lightweight speed sample."""

import threading
import time

from PySide6.QtCore import QThread

from .models import size
from .services.accounts import diagnose
from .services.download import Download, Stop


class Task(QThread):
    def __init__(self, fn, phase, parent):
        super().__init__(parent)
        self.fn, self.phase = fn, phase
        self.result, self.error = None, None
        self.request = threading.Event()
        self.action = "Paused"
        self.speed = ""
        self.authenticated = ""
        self.suspended = self.revalidate = False

    def run(self):
        try:
            self.result = self.fn(self)
        except Exception as exc:
            self.error = diagnose(exc, self.phase)
        finally:
            self.fn = None

    def check(self):
        if self.request.is_set():
            raise Stop()


def execute(task, store, client, job, plan):
    store.run("DELETE FROM retries WHERE job=?", job)
    started = time.monotonic()

    def progress(total, posts):
        elapsed = time.monotonic() - started
        if elapsed > 0.3:
            task.speed = size(total / elapsed) + "/s"
            if 1 < posts < plan.limit:
                seconds = int(elapsed / (posts - 1) * (plan.limit - posts + 1))
                task.speed += f"    •    ~{seconds // 60}m {seconds % 60}s left"

    engine = Download(store, job, plan, task.check, progress)
    try:
        loader = client.connect(plan.account, task.check)
        task.authenticated = plan.account
        state = engine.run(loader)
    except Stop:
        state = task.action
    except Exception as exc:
        issue = diagnose(exc, "Archive")
        if issue.hold:
            task.suspended = True
            task.revalidate = issue.revalidate or not getattr(task, "authenticated", "")
            store.set("hold", str(issue))
        count = engine.stats["failed"]
        if not count or issue not in engine.errors:
            store.run("DELETE FROM retries WHERE job=?", job)
            count += 1
        store.update(job, failed=count, message=str(issue), detail=issue.detail, current="Failed")
        store.log(job, str(issue))
        state = "Failed"
    store.update(job, status=state, ended=time.time() if state != "Paused" else None)
    store.log(job, state)
    return state
