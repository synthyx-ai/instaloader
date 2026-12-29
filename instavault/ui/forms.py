import os
import sys
import winreg
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDateEdit,
    QFileDialog,
    QGridLayout,
    QInputDialog,
    QLineEdit,
    QMessageBox,
    QSpinBox,
)

from ..database import checksum
from ..models import LIMITS, MEDIA, Plan, parse, username, utc
from ..services.accounts import preview
from .common import add, box, button, card, combo, error, label, row, scroll


def calendar(date):
    w = QDateEdit(date)
    w.setCalendarPopup(True)
    w.setDisplayFormat("MMM d, yyyy")
    return w


def stamp(widget, days=0):
    return utc(datetime.combine(widget.date().addDays(days).toPython(), datetime.min.time()))


def field(text, widget):
    return add(box(gap=5), label(text, "muted"), widget)


def check(text, value):
    w = QCheckBox(text)
    w.setChecked(value)
    return w


def startup(enabled):
    exe = Path(sys.executable)
    if getattr(sys, "frozen", False):
        cmd = f'"{exe}"'
    else:
        cmd = f'"{exe.with_name("pythonw.exe")}" "{Path(__file__).resolve().parents[2] / "desktop.py"}"'
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        r"Software\Microsoft\Windows\CurrentVersion\Run",
        0,
        winreg.KEY_SET_VALUE,
    ) as key:
        if enabled:
            winreg.SetValueEx(key, "SynthyxInstaVault", 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(key, "SynthyxInstaVault")
            except FileNotFoundError:
                pass


class Options:
    def __init__(self, window, settings=False):
        self.window, self.settings = window, settings
        d = window.defaults
        self.limit = combo(
            [f"Latest {n} posts" for n in LIMITS]
            + ["All posts", "Custom limit"]
            + ([] if settings else ["Date range", "New since last success"])
        )
        self.count = QSpinBox()
        self.count.setRange(1, 10000000)
        self.start = calendar(QDate.currentDate().addMonths(-1))
        self.end = calendar(QDate.currentDate())
        self.dates = row(self.start, label("through"), self.end)
        self.limit.currentIndexChanged.connect(self.adjust)
        self.scope = card(
            row(label("Post limit", "section"), None, self.limit, self.count, self.dates),
            label(
                "Applies to the combined timeline and separately to tagged posts. One post may contain several files. Dates use UTC.",
                "muted",
                True,
            ),
        )
        self.checks = {}
        grid = QGridLayout()
        grid.setSpacing(11)
        for i, name in enumerate(MEDIA):
            w = check(name, name in d["selection"])
            self.checks[name] = w
            grid.addWidget(w, i // 4, i % 4)
        self.media = card(
            row(
                label("Media selection", "section"),
                None,
                button("Media only", lambda: self.select(MEDIA[:4]), "link"),
                button("Select all", lambda: self.select(MEDIA), "link"),
                button("Clear all", lambda: self.select([]), "link"),
            )
        )
        self.media.layout().addLayout(grid)
        self.reels_tab = check("Also scan the separate Reels tab", False)
        self.reels_tab.setEnabled(self.checks["Reels"].isChecked())
        self.checks["Reels"].toggled.connect(self.reels_tab.setEnabled)
        self.media.layout().addWidget(self.reels_tab)
        self.media.layout().addWidget(
            label(
                "Reels in the profile feed are included when selected. The separate tab requires sign-in and additional requests.",
                "muted",
                True,
            )
        )
        self.root = QLineEdit(d["root"])
        self.pattern = QLineEdit(d["pattern"])
        self.folders = check("Media type folders", d["folders"])
        self.months = check("Year / month folders", d["months"])
        self.duplicate = combo(["Skip existing", "Keep another copy"])
        self.duplicate.setCurrentText(d["duplicate"])
        self.destination = card(
            label("Destination", "section"),
            row(
                (self.root, 1),
                button("Browse", self.choose, symbol="folder"),
                button("Open", lambda: window.open_folder(self.root.text())),
            ),
            row(self.folders, self.months, None, self.duplicate),
            row(label("Filename"), (self.pattern, 1)),
            label(
                "Fields   {username}   {date}   {shortcode}   {id}   {position}   {type}", "muted", True
            ),
        )
        self.reset()

    def reset(self):
        d = self.window.defaults
        n = d["limit"]
        self.limit.setCurrentIndex(LIMITS.index(n) if n in LIMITS else 7 if n else 6)
        self.count.setValue(n or 25)
        self.adjust()
        self.select(d["selection"])
        self.reels_tab.setChecked(d["reels_tab"])
        self.root.setText(d["root"])
        self.pattern.setText(d["pattern"])
        self.folders.setChecked(d["folders"])
        self.months.setChecked(d["months"])
        self.duplicate.setCurrentText(d["duplicate"])

    def adjust(self):
        self.count.setVisible(self.limit.currentIndex() == 7)
        self.dates.setVisible(self.limit.currentIndex() == 8)

    def select(self, names):
        for name, widget in self.checks.items():
            widget.setChecked(name in names)

    def choose(self):
        path = QFileDialog.getExistingDirectory(self.window, "Download folder", self.root.text())
        if path:
            self.root.setText(os.path.normpath(path))
            if not self.settings:
                self.window.store.set("last", self.root.text())

    def values(self):
        i = self.limit.currentIndex()
        return {
            "limit": LIMITS[i] if i < 6 else self.count.value() if i == 7 else 0,
            "root": self.root.text().strip(),
            "pattern": self.pattern.text().strip(),
            "folders": self.folders.isChecked(),
            "months": self.months.isChecked(),
            "duplicate": self.duplicate.currentText(),
            "reels_tab": self.reels_tab.isChecked() and self.checks["Reels"].isChecked(),
            "selection": [n for n, w in self.checks.items() if w.isChecked()],
        }


class NewDownload:
    def __init__(self, window):
        self.window = window
        self.options = o = Options(window)
        o.root.setText(window.store.get("last", window.defaults["root"]))
        self.target = QLineEdit()
        self.target.setPlaceholderText("Username, @handle or Instagram URL")
        self.target.setClearButtonEnabled(True)
        self.target.returnPressed.connect(self.fetch)
        self.fetch_button = button("Fetch profile", self.fetch, symbol="search")
        self.preview = box(True, 15, 14, "soft")
        self.preview.hide()
        self.picture, self.info = label(), label("", "", True)
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        add(
            self.preview,
            self.picture,
            (self.info, 1),
            button("Save profile", lambda: window.profiles.edit(self.name)),
        )
        self.note = label("", "muted", True)
        self.target.textChanged.connect(self.changed)
        self.changed()
        self.widget = scroll(
            add(
                box(gap=16),
                card(
                    label("Instagram source", "section"),
                    row((self.target, 1), self.fetch_button),
                    self.note,
                    self.preview,
                ),
                o.scope,
                o.media,
                o.destination,
                None,
            )
        )
        self.actions = row(
            button("Add paused", lambda: self.submit(True)),
            button("Start download", self.submit, "primary", "New Download"),
        )

    def changed(self):
        self.preview.hide()
        try:
            kind, value = parse(self.target.text())
            self.note.setText(
                f"{kind.title()}   /   {value}"
                + ("   •   One post. Timeline limits do not apply." if kind != "profile" else "")
            )
            self.options.scope.setVisible(kind == "profile")
            self.options.reels_tab.setVisible(kind == "profile")
        except ValueError:
            self.note.setText("Profiles, individual posts and reels are supported.")
            self.options.scope.show()
            self.options.reels_tab.show()

    def fetch(self):
        try:
            target = parse(self.target.text())
        except ValueError as exc:
            return error(self.window, exc)
        account = self.window.account

        def load(task):
            loader = self.window.client.connect(account)
            task.authenticated = account
            return preview(loader, target)

        original = self.target.text()

        def show(data):
            if self.target.text() != original:
                return
            self.name = data["username"]
            pix = QPixmap()
            self.picture.clear()
            if data.get("image") and pix.loadFromData(data["image"]):
                self.picture.setPixmap(pix.scaled(86, 86, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            status = {True: "Private", False: "Public"}.get(data["is_private"], "Visibility unknown")
            verified = "   ✓ Verified" if data["is_verified"] else ""
            counts = "    •    ".join(
                (f"{data[k]:,}" if data[k] is not None else "—") + " " + t
                for k, t in [
                    ("followers", "followers"),
                    ("followees", "following"),
                    ("mediacount", "posts"),
                ]
            )
            self.info.setText(
                f"@{self.name}   {data['full_name'] or ''}{verified}   •   {status}\n{counts}\n{data['biography'] or ''}"
            )
            self.preview.show()

        self.window.work(load, show, "Profile lookup")

    def submit(self, paused=False):
        try:
            kind, value = parse(self.target.text())
            o = self.options
            target = (
                value
                if kind == "profile"
                else f"https://www.instagram.com/{'p' if kind == 'post' else 'reel'}/{value}/"
            )
            plan = Plan(target, self.window.account, **o.values())
            if kind != "profile":
                plan.limit = 1
                if not set(plan.selection).difference(MEDIA[4:8]):
                    raise ValueError("Select a post media type or metadata for this link.")
            elif o.limit.currentIndex() == 8:
                plan.after, plan.before = stamp(o.start), stamp(o.end, 1)
            elif o.limit.currentIndex() == 9:
                plan.incremental = True
            plan.validate()
        except ValueError as exc:
            return error(self.window, exc)
        self.window.store.set("last", plan.root)
        self.window.enqueue(plan, paused)


class Settings:
    def __init__(self, window):
        self.window = window
        self.accounts = combo([])
        self.accounts.setMinimumWidth(175)
        self.status = label("", "muted", True)
        self.hold = label("", "warning", True)
        self.resume = button("Resume scheduling", self.unhold)
        self.options = o = Options(window, True)
        self.theme = combo(["Charcoal", "Midnight violet"])
        self.theme.setCurrentText(window.defaults["theme"])
        self.prefs = {
            key: check(text, window.defaults[key])
            for key, text in [
                ("notify", "Desktop notifications"),
                ("tray", "Minimize to system tray"),
                ("hashes", "Verify SHA-256 file hashes"),
                ("startup", "Start with Windows"),
                ("verbose", "Detailed download log"),
            ]
        }
        self.widget = scroll(
            add(
                box(gap=16),
                card(
                    label("Instagram accounts", "section"),
                    self.status,
                    row(
                        (self.accounts, 1),
                        button("Use && validate", self.use),
                        button("Sign in", self.login),
                        button("Log out", self.logout),
                    ),
                    label(
                        "Local Instaloader sessions are read only. Signing out removes the active app login and leaves the CLI session intact.",
                        "muted",
                        True,
                    ),
                    self.hold,
                    self.resume,
                ),
                card(
                    row(label("Appearance & behavior", "section"), None, self.theme),
                    row(self.prefs["notify"], self.prefs["tray"], None),
                    row(self.prefs["startup"], self.prefs["verbose"], None),
                    self.prefs["hashes"],
                ),
                o.scope,
                o.media,
                o.destination,
                card(
                    label("Local storage", "section"),
                    label(str(window.store.home), "muted", True),
                    row(
                        button("Clear thumbnails", self.clean),
                        button("Verify files & optimize", self.verify),
                        None,
                    ),
                ),
                None,
            )
        )
        self.actions = button("Save settings", self.save, "primary", "check")

    def refresh(self):
        w = self.window
        self.accounts.clear()
        self.accounts.addItems(sorted(w.client.sessions.available()))
        self.accounts.setCurrentText(w.account)
        self.status.setText(w.identity.text() + "   •   " + w.state.text())
        hold = w.store.hold_reason()
        self.hold.setText("Automation suspended. " + hold)
        self.hold.setVisible(bool(hold))
        self.resume.setVisible(bool(hold))

    def unhold(self):
        self.window.store.set("hold", "")
        self.refresh()

    def use(self):
        name = self.accounts.currentText()
        if not name:
            return self.login()

        def validate(task):
            self.window.client.connect(name)
            return name

        self.window.work(validate, self.window.auth, "Session validation")

    def login(self):
        w = self.window
        if w.task:
            return w.flash("Wait for the active task or pause it")
        name, ok = QInputDialog.getText(w, "Instagram login", "Username")
        if not ok:
            return
        try:
            name = username(name.strip().removeprefix("@"))
        except ValueError as exc:
            return error(w, exc)

        def prompt(second=False):
            secret, ok = QInputDialog.getText(
                w, "Instagram login", "Two-factor code" if second else "Password", QLineEdit.Password
            )
            if ok and secret:
                w.work(
                    lambda task: w.client.login(name, secret, second),
                    lambda result: w.auth(result) if result else prompt(True),
                    "Sign in",
                )
            else:
                w.client.pending = None

        prompt()

    def logout(self):
        w = self.window
        if w.task:
            return error(w, "Pause the active job first.")
        if w.account:
            w.client.sessions.forget(w.account)
            w.store.set("hold", "Signed out. Validate an account before resuming.")
            w.store.run("UPDATE jobs SET status='Paused' WHERE status='Queued'")
            w.auth("")

    def save(self):
        w = self.window
        d = self.options.values()
        try:
            Plan("archive_user", **d).validate()
            d.update({k: v.isChecked() for k, v in self.prefs.items()}, theme=self.theme.currentText())
            if w.defaults["startup"] != d["startup"]:
                startup(d["startup"])
        except (ValueError, OSError) as exc:
            return error(w, exc)
        w.defaults = d
        w.store.set("defaults", d)
        w.store.set("last", d["root"])
        w.new.options.reset()
        w.style_app()
        w.flash("Settings saved")

    def clean(self):
        def clear(task):
            for file in self.window.cache.glob("*.jpg"):
                file.unlink(missing_ok=True)

        self.window.work(
            clear, lambda _: self.window.flash("Thumbnail cache cleared"), "Cache maintenance"
        )

    def verify(self):
        store = self.window.store

        def verify_files(task):
            missing = 0
            for item in store.run("SELECT id,path,bytes,sha256 FROM files"):
                task.check()
                try:
                    lost = Path(item["path"]).stat().st_size != item["bytes"]
                    if not lost and (item["sha256"] or self.window.defaults["hashes"]):
                        digest = checksum(item["path"], task.check)
                        if item["sha256"]:
                            lost = digest != item["sha256"]
                        else:
                            store.run("UPDATE files SET sha256=? WHERE id=?", digest, item["id"])
                except OSError:
                    lost = True
                missing += int(lost)
                store.run("UPDATE files SET missing=? WHERE id=?", int(lost), item["id"])
            store.run("PRAGMA optimize")
            result = store.one("PRAGMA quick_check")[0]
            return f"Database {result}   •   {missing} missing or changed files"

        self.window.work(
            verify_files,
            lambda message: QMessageBox.information(self.window, "Database maintenance", message),
            "Database maintenance",
        )
