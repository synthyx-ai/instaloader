import json
import os
import sys
import time
from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve,
    QLockFile,
    QPropertyAnimation,
    QSize,
    Qt,
    QTimer,
    QUrl,
)
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QGraphicsOpacityEffect,
    QMainWindow,
    QMenu,
    QMessageBox,
    QStackedWidget,
    QSystemTrayIcon,
)

from .database import Store
from .models import DEFAULT, Plan, parse
from .services.accounts import Client, Sessions
from .ui.common import ART, CYAN, add, box, button, error, icon, label, row
from .ui.forms import NewDownload, Settings
from .ui.library import Library, Thumbnails
from .ui.pages import Dashboard, Jobs, Profiles
from .workers import Task, execute

PAGES = [
    "Dashboard",
    "New Download",
    "Download Queue",
    "Media Library",
    "Saved Profiles",
    "Download History",
    "Settings",
]


class Window(QMainWindow):
    def __init__(self, home, external):
        super().__init__()
        self.setWindowTitle("Synthyx InstaVault")
        self.setWindowIcon(QIcon(str(ART / "vault.ico")))
        self.resize(1280, 880)
        self.setMinimumSize(1060, 690)
        self.store = Store(home)
        self.store.recover()
        self.cache = home / "Thumbnails"
        self.cache.mkdir(exist_ok=True)
        self.defaults = DEFAULT | self.store.get("defaults", {})
        self.client = Client(Sessions(home, external))
        self.task = self.running = None
        self.closing = False
        self.last_schedule = 0
        self.thumbs = Thumbnails(self)
        self.style_app()
        available = self.client.sessions.available()
        self.account = self.store.get("account", next(iter(available)) if len(available) == 1 else "")
        if self.account not in available:
            self.account = ""
        self.side = box(gap=6, pad=15, role="side")
        self.side.setFixedWidth(228)
        logo = label()
        logo.setPixmap(self.windowIcon().pixmap(46, 46))
        brand = row(
            logo, add(box(gap=0), label("SYNTHYX", "eyebrow"), label("InstaVault", "brand")), None
        )
        brand.layout().setContentsMargins(5, 10, 0, 19)
        add(self.side, brand)
        self.nav = []
        for i, name in enumerate(PAGES):
            if i in (0, 3, 6):
                group = label(["WORKSPACE", "ARCHIVE", "SYSTEM"][i // 3], "eyebrow")
                group.setContentsMargins(13, 18, 0, 5)
                add(self.side, group)
            nav = button("   " + name, lambda i=i: self.go(i), "nav", name)
            nav.setIconSize(QSize(20, 20))
            nav.setCheckable(True)
            self.nav.append(nav)
            add(self.side, nav)
        self.identity = label("", "strong")
        self.state = label("", "muted", True)
        self.sidebar_status(False)
        add(
            self.side,
            None,
            box(role="rule"),
            add(
                box(gap=5, pad=11),
                label("INSTAGRAM", "eyebrow"),
                self.identity,
                self.state,
                button("Manage account", lambda: self.go(6), "link", "arrow"),
            ),
        )
        self.stack = QStackedWidget()
        self.title = label("", "title")
        self.busy = label("", "cyan")
        self.toast = label("", "badge")
        self.toast.hide()
        self.timer = QTimer(self, singleShot=True, interval=4500)
        self.timer.timeout.connect(self.toast.hide)
        self.heading = row(self.title, None, self.busy, self.toast)
        content = add(box(gap=20, pad=30), self.heading, (self.stack, 1))
        root = row(self.side, (content, 1), gap=0)
        root.setObjectName("root")
        self.setCentralWidget(root)
        self.profiles = Profiles(self)
        self.new = NewDownload(self)
        self.settings = Settings(self)
        self.queue = Jobs(self)
        self.library = Library(self)
        self.pages = [
            Dashboard(self),
            self.new,
            self.queue,
            self.library,
            self.profiles,
            Jobs(self, True),
            self.settings,
        ]
        for page in self.pages:
            self.stack.addWidget(page.widget)
            if getattr(page, "actions", None):
                add(self.heading, page.actions)
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        self.tray.setToolTip("Synthyx InstaVault")
        menu = QMenu(self)
        menu.addAction("Open InstaVault", self.restore)
        menu.addAction("Quit", self.close)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: self.restore() if reason == QSystemTrayIcon.Trigger else None
        )
        self.tray.setVisible(self.defaults["tray"] or self.defaults["notify"])
        self.go(0)
        self.clock = QTimer(self, interval=750)
        self.clock.timeout.connect(self.tick)
        self.clock.start()

    def style_app(self):
        css = (ART / "style.qss").read_text(encoding="utf8")
        for key in ("down", "check"):
            path = self.cache / (key + ".png")
            icon(key, "#07191c" if key == "check" else "#afbad0", 18).pixmap(36, 36).save(str(path))
            css = css.replace("CHECK" if key == "check" else "ARROW", path.as_posix())
        if self.defaults["theme"] == "Midnight violet":
            css = (
                css.replace("#101319", "#151223")
                .replace("#191d26", "#201d32")
                .replace("#0a0c11", "#100d1c")
                .replace("#50e2ee", "#bc9bff")
            )
        QApplication.instance().setStyleSheet(css)
        if hasattr(self, "tray"):
            self.tray.setVisible(self.defaults["tray"] or self.defaults["notify"])

    def restore(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def changeEvent(self, event):
        super().changeEvent(event)
        if (
            self.isMinimized()
            and hasattr(self, "tray")
            and self.defaults["tray"]
            and QSystemTrayIcon.isSystemTrayAvailable()
        ):
            QTimer.singleShot(0, self.hide)

    def sidebar_status(self, verified):
        name = "@" + self.account if self.account else "Guest"
        self.identity.setToolTip(name)
        self.identity.setText(self.identity.fontMetrics().elidedText(name, Qt.ElideRight, 170))
        self.state.setText(
            "●  Authenticated"
            if verified
            else "●  Session unverified"
            if self.account
            else "○  Signed out"
        )
        self.state.setStyleSheet("color:#64dbc2" if verified else "")

    def auth(self, name):
        self.account = name
        self.store.set("account", name)
        self.sidebar_status(bool(name))
        self.settings.refresh()
        self.flash("Account verified" if name else "Signed out")

    def go(self, i):
        self.stack.setCurrentIndex(i)
        self.title.setText(PAGES[i])
        for j, page in enumerate(self.pages):
            self.nav[j].setChecked(j == i)
            self.nav[j].setIcon(icon(PAGES[j], CYAN if j == i else "#a6b1c5"))
            if getattr(page, "actions", None):
                page.actions.setVisible(j == i)
        if hasattr(self.pages[i], "refresh"):
            self.pages[i].refresh()
        if i != 3:
            effect = QGraphicsOpacityEffect(self.stack)
            self.stack.setGraphicsEffect(effect)
            self.fade = QPropertyAnimation(effect, b"opacity", self)
            self.fade.setStartValue(0.72)
            self.fade.setEndValue(1.0)
            self.fade.setDuration(180)
            self.fade.setEasingCurve(QEasingCurve.OutCubic)
            self.fade.finished.connect(lambda: self.stack.setGraphicsEffect(None))
            self.fade.start(QPropertyAnimation.DeleteWhenStopped)
        if i == 1:
            self.new.target.setFocus()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "library"):
            QTimer.singleShot(100, self.library.visible)

    def flash(self, message):
        self.toast.setText(message)
        self.toast.setToolTip(message)
        self.toast.setMaximumWidth(340)
        self.toast.show()
        self.timer.start()

    def open_folder(self, folder):
        try:
            path = Path(folder)
            if not path.is_absolute():
                raise ValueError("Choose an absolute folder first.")
            path.mkdir(parents=True, exist_ok=True)
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
                raise OSError("Explorer could not open the folder.")
        except (OSError, ValueError) as exc:
            error(self, exc)

    def incremental(self, name):
        d = self.defaults
        return Plan(
            name,
            self.account,
            limit=0,
            incremental=True,
            **{
                k: d[k]
                for k in ("root", "selection", "folders", "months", "pattern", "duplicate", "reels_tab")
            },
        )

    def enqueue(self, plan, paused=False):
        job = self.store.enqueue(plan, "Paused" if paused else "Queued")
        self.go(2)
        self.queue.table.selectRow(next(i for i, r in enumerate(self.queue.rows) if r["id"] == job))
        self.tick()

    def work(self, fn, done, phase):
        if self.task:
            return self.flash("Wait for the active task or pause it")
        task = Task(fn, phase, self)
        self.task = task
        self.busy.setText(phase + "…")

        def finish():
            self.task = None
            self.busy.clear()
            self.running = None
            task.deleteLater()
            if self.closing:
                self.close()
                return
            if task.authenticated and task.authenticated == self.account:
                self.sidebar_status(True)
            if task.suspended:
                if task.revalidate:
                    self.sidebar_status(False)
                self.store.run("UPDATE jobs SET status='Paused' WHERE status='Queued'")
            if task.error:
                if task.error.hold:
                    self.store.set("hold", str(task.error))
                    if task.error.revalidate or phase in ("Session validation", "Sign in"):
                        self.sidebar_status(False)
                error(self, task.error)
            else:
                done(task.result)
            if self.stack.currentIndex() == 6:
                self.settings.refresh()

        task.finished.connect(finish, Qt.QueuedConnection)
        task.start()

    def tick(self):
        if self.closing:
            return
        if time.monotonic() - self.last_schedule > 60:
            self.last_schedule = time.monotonic()
            self.store.schedule(self.defaults)
        if not self.task and not self.client.pending and QApplication.activeModalWidget() is None:
            for job in self.store.run("SELECT * FROM jobs WHERE status='Queued' ORDER BY id"):
                plan = Plan(**json.loads(job["plan"]))
                if plan.scheduled and self.store.get("hold"):
                    continue
                if plan.account != self.account:
                    self.store.update(
                        job["id"],
                        status="Paused",
                        current="Select "
                        + ("@" + plan.account if plan.account else "Guest")
                        + " in Settings, then resume",
                    )
                    continue
                self.running = key = job["id"]
                if job["posts"] or job["saved"]:
                    plan.duplicate = "Skip existing"
                self.store.update(
                    key,
                    status="Running",
                    message="",
                    detail="",
                    current="Connecting…",
                    saved=0,
                    media=0,
                    posts=0,
                    skipped=0,
                    failed=0,
                )

                def done(state, plan=plan):
                    if self.defaults["notify"] and state != "Paused":
                        self.tray.showMessage(
                            "Synthyx InstaVault", parse(plan.target)[1] + "  •  " + state
                        )

                self.work(
                    lambda task, key=key, plan=plan: execute(task, self.store, self.client, key, plan),
                    done,
                    "Downloading",
                )
                break
        i = self.stack.currentIndex()
        if i in (0, 2):
            self.pages[i].refresh()

    def closeEvent(self, event):
        if self.task:
            self.closing = True
            self.task.request.set()
            self.busy.setText("Stopping safely…")
            event.ignore()
            return
        self.clock.stop()
        self.tray.hide()
        self.thumbs.videos.clear()
        self.thumbs.advance()
        self.thumbs.pool.clear()
        self.thumbs.pool.waitForDone()
        event.accept()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("Synthyx InstaVault")
    app.setStyle("Fusion")
    base = Path(os.environ["LOCALAPPDATA"])
    home = base / "Synthyx" / "InstaVault"
    home.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(home / "app.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        QMessageBox.information(
            None, "InstaVault", "InstaVault is already running or its data directory is locked."
        )
        return 1
    window = Window(home, base / "Instaloader")
    window.show()
    return app.exec()
