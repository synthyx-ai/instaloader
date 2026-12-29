import json
import time

from PySide6.QtCore import QSize
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QHeaderView,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QSizePolicy,
    QSpinBox,
    QTableWidgetItem,
    QVBoxLayout,
)

from ..models import Plan, local, parse, size, username
from .common import (
    CYAN,
    PURPLE,
    Banner,
    add,
    box,
    button,
    card,
    combo,
    error,
    icon,
    label,
    row,
    scroll,
    table,
)
from .library import VISIBLE, Viewer

DONE = ("Completed", "Up to date", "No matching files", "No matching posts", "No new items")
ACTIVE = ("Running", "Pausing", "Cancelling")


def cells(grid, index, values):
    for col, value in enumerate(values):
        item = QTableWidgetItem(str(value))
        item.setToolTip(str(value))
        if value in ("Completed", "Running", "Up to date"):
            item.setForeground(QColor(CYAN))
        elif value in ("Paused", "Queued"):
            item.setForeground(QColor(PURPLE))
        elif value == "Failed":
            item.setForeground(QColor("#ff9393"))
        grid.setItem(index, col, item)


class Profiles:
    def __init__(self, window):
        self.w = window
        self.table = table(["Profile", "Category", "Tags", "Last saved", "Media", "Storage", "Schedule"])
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.doubleClicked.connect(lambda _: self.edit_selected())
        self.actions = button("Save profile", self.edit, "primary", "plus")
        self.note = label("", "muted", True)
        self.widget = add(
            box(gap=15),
            self.note,
            (self.table, 1),
            row(
                button("Update selected", self.update, "primary", "New Download"),
                button("Select all", self.table.selectAll),
                button("Edit", self.edit_selected),
                None,
                button("Remove", self.remove, "danger"),
            ),
        )

    def refresh(self):
        self.rows = list(
            self.w.store.run(f"""SELECT p.*,max(f.added) AS last,count(f.id) AS n,
            coalesce(sum(f.bytes),0) AS total FROM profiles p LEFT JOIN files f
            ON p.name=f.profile AND {VISIBLE} GROUP BY name ORDER BY name""")
        )
        self.table.setRowCount(len(self.rows))
        for i, r in enumerate(self.rows):
            hours = r["hours"]
            cells(
                self.table,
                i,
                [
                    r["name"],
                    r["category"],
                    r["tags"],
                    local(r["last"]),
                    r["n"],
                    size(r["total"]),
                    {0: "Manual", 24: "Daily", 168: "Weekly"}.get(hours, f"Every {hours}h"),
                ],
            )
        self.note.setText(
            "Select one or more profiles to archive new content. Scheduled updates run while InstaVault is open."
            if self.rows
            else "Save a profile to organize its archive, add notes or schedule new content updates."
        )

    def selected(self):
        return [self.rows[item.row()] for item in self.table.selectionModel().selectedRows()]

    def edit_selected(self):
        rows = self.selected()
        if len(rows) != 1:
            return self.w.flash("Select one profile to edit")
        self.edit(rows[0]["name"])

    def edit(self, name=""):
        record = self.w.store.one("SELECT * FROM profiles WHERE name=?", name)
        d = QDialog(self.w)
        d.setWindowTitle("Saved profile")
        d.setMinimumWidth(460)
        layout = QVBoxLayout(d)
        user = QLineEdit(name)
        user.setReadOnly(bool(record))
        user.setPlaceholderText("Instagram username")
        category = QLineEdit(record["category"] if record else "")
        category.setPlaceholderText("Category")
        tags = QLineEdit(record["tags"] if record else "")
        tags.setPlaceholderText("Tags, separated by commas")
        notes = QPlainTextEdit()
        notes.setPlaceholderText("Personal notes")
        if record:
            notes.setPlainText(record["notes"])
        schedule = combo(["Manual", "Daily", "Weekly", "Custom interval"])
        hours = QSpinBox()
        hours.setRange(1, 8760)
        hours.setSuffix(" hours")
        n = record["hours"] if record else 0
        hours.setValue(n or 48)
        schedule.setCurrentIndex({0: 0, 24: 1, 168: 2}.get(n, 3))
        hours.setVisible(schedule.currentIndex() == 3)
        schedule.currentIndexChanged.connect(lambda i: hours.setVisible(i == 3))
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(d.accept)
        buttons.rejected.connect(d.reject)
        for widget in (
            label("Profile details", "section"),
            user,
            row(category, tags),
            notes,
            label("Update schedule", "section"),
            row(schedule, hours),
            label(
                "New content only. Uses current account and default media settings. The first update has no date cutoff.",
                "muted",
                True,
            ),
            buttons,
        ):
            layout.addWidget(widget)
        while d.exec():
            try:
                value = username(user.text().strip().removeprefix("@"))
                interval = [0, 24, 168, hours.value()][schedule.currentIndex()]
                if interval and not self.w.account:
                    raise ValueError("Choose an account in Settings before scheduling.")
                if not record and self.w.store.one("SELECT 1 FROM profiles WHERE name=?", value):
                    raise ValueError("Already saved. Use Edit to change this profile.")
                self.w.store.save_profile(
                    value, category.text(), tags.text(), notes.toPlainText(), interval, self.w.account
                )
                self.refresh()
                self.w.flash("Saved @" + value)
                break
            except ValueError as exc:
                error(self.w, exc)

    def update(self):
        rows = self.selected()
        if not rows:
            return self.w.flash("Select profiles to update")
        for r in rows:
            self.w.store.enqueue(self.w.incremental(r["name"]))
        self.w.go(2)

    def remove(self):
        rows = self.selected()
        if (
            rows
            and QMessageBox.question(
                self.w,
                "Remove saved profiles?",
                "Remove the selected profiles and their schedules? Downloaded files will be kept.",
            )
            == QMessageBox.Yes
        ):
            for r in rows:
                self.w.store.run("DELETE FROM profiles WHERE name=?", r["name"])
            self.refresh()


class Jobs:
    def __init__(self, w, history=False):
        self.w, self.history = w, history
        self.table = table(
            ["Profile / target", "Status", "Posts", "Media", "Saved", "Skipped", "Failed", "Added"]
        )
        self.table.horizontalHeader().setSectionResizeMode(7, QHeaderView.ResizeToContents)
        self.table.setMinimumHeight(140)
        self.table.itemSelectionChanged.connect(self.detail)
        self.file = label("", "strong", True)
        self.metrics = label("", "muted", True)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMinimumHeight(74)
        self.log.setMaximumHeight(146)
        self.issue = button("Error details", self.details, "link")
        self.open = button("Open folder", self.folder, symbol="folder")
        self.retry = button("Retry failed", self.retry_job)
        self.start = button("Start / resume", self.resume, "primary", "play")
        self.pause = button("Pause", lambda: self.stop("Paused"), symbol="pause")
        self.cancel = button("Cancel", lambda: self.stop("Cancelled"), "danger", "stop")
        self.actions = None if history else button("Clear completed", self.clear)
        self.info = label("", "muted", True)
        self.rows = []
        self.last = None
        controls = [self.retry, None, self.issue, self.open]
        if not history:
            controls = [self.start, self.pause, self.cancel] + controls
        self.widget = add(
            box(gap=14),
            self.info,
            (self.table, 1),
            card(self.file, self.metrics, self.bar, row(*controls), self.log),
        )

    def selected(self):
        i = self.table.currentRow()
        return self.rows[i] if 0 <= i < len(self.rows) else None

    def refresh(self, focus=None):
        old = self.selected()
        focus = focus or (old["id"] if old else None)
        condition = "ended IS NOT NULL" if self.history else "hidden=0"
        rows = list(
            self.w.store.run(
                "SELECT * FROM jobs WHERE "
                + condition
                + (" ORDER BY id DESC" if self.history else " ORDER BY ended IS NOT NULL,id")
            )
        )
        if rows != self.rows:
            self.table.blockSignals(True)
            self.table.setRowCount(len(rows))
            self.rows = rows
            chosen = 0
            for i, r in enumerate(rows):
                if r["id"] == focus:
                    chosen = i
                cells(
                    self.table,
                    i,
                    [
                        r["profile"] or parse(r["target"])[1],
                        r["status"],
                        r["posts"],
                        r["media"],
                        r["saved"],
                        r["skipped"],
                        r["failed"],
                        local(r["created"]),
                    ],
                )
            if rows:
                self.table.selectRow(chosen)
            self.table.blockSignals(False)
        self.info.setText(
            ("Automation suspended. " + self.w.store.hold_reason() + "   •   See Settings")
            if self.w.store.get("hold")
            else (
                "Saved includes media and sidecar files. Select a job to inspect its log."
                if rows
                else "No jobs here yet. Start a download from New Download."
            )
        )
        self.detail()

    def detail(self):
        r = self.selected()
        state = r["status"] if r else ""
        self.start.setEnabled(state in ("Queued", "Paused", "Cancelled"))
        self.start.setText("Resume" if state == "Paused" else "Start")
        self.pause.setEnabled(state in ("Queued", "Running"))
        self.cancel.setEnabled(state in ("Queued", "Running", "Paused"))
        self.issue.setVisible(bool(r and r["detail"]))
        self.retry.setVisible(state == "Failed")
        if not self.history:
            for w in (self.start, self.pause, self.cancel):
                w.setVisible(state != "Failed")
        self.open.setEnabled(bool(r))
        if not r:
            self.file.setText("Download activity")
            self.metrics.setText("Select a job to see its progress.")
            self.bar.setRange(0, 100)
            self.bar.setValue(0)
            self.log.clear()
            self.last = None
            return
        p = Plan(**json.loads(r["plan"]))
        name = r["profile"] or parse(r["target"])[1]
        speed = self.w.task.speed if self.w.task and self.w.running == r["id"] else ""
        stage = r["current"] or state
        if state == "Failed":
            stage = "Stopped at the Reels tab" if r["detail"].startswith("Reels tab") else "Failed"
        self.file.setText(f"{name}    /    {stage}")
        self.retry.setText(
            "Retry feed only"
            if state == "Failed" and r["detail"].startswith("Reels tab") and not p.reels_tab
            else "Retry failed"
        )
        self.file.setToolTip("Account  •  " + (p.account or "Guest") + "    |    " + p.root)
        total = p.limit or "all"
        multi = bool({"Stories", "Highlights", "Tagged posts"}.intersection(p.selection))
        self.metrics.setText(
            f"Post {r['posts']}   /   {total}{' + extras' if multi else ''}      •      {r['media']} media files      {speed}"
        )
        busy = (not p.limit or multi) and state in ACTIVE
        self.bar.setRange(0, 0 if busy else 100)
        self.bar.setValue(
            100
            if state in DONE
            else min(99, int(100 * r["posts"] / p.limit))
            if p.limit and not multi
            else 0
        )
        logs = list(
            self.w.store.run("SELECT * FROM events WHERE job=? ORDER BY id DESC LIMIT 200", r["id"])
        )
        marker = (r["id"], logs[0]["id"] if logs else 0)
        if marker != self.last:
            self.last = marker
            self.log.setPlainText(
                "\n".join(
                    time.strftime("%H:%M:%S", time.localtime(e["stamp"]))
                    + "    "
                    + self.w.store.describe_issue(e["message"])
                    for e in reversed(logs)
                )
            )
            self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())

    def details(self):
        from ..services.accounts import Failure

        r = self.selected()
        if r:
            error(self.w, Failure(self.w.store.describe_issue(r["message"]), r["detail"]))

    def folder(self):
        r = self.selected()
        if r:
            self.w.open_folder(r["folder"] or json.loads(r["plan"])["root"])

    def clear(self):
        self.w.store.run("UPDATE jobs SET hidden=1 WHERE status IN (?,?,?,?,?,?)", *DONE, "Cancelled")
        self.refresh()

    def stop(self, state):
        r = self.selected()
        if not r:
            return
        if r["id"] == self.w.running and self.w.task and self.w.task.isRunning():
            self.w.task.action = state
            self.w.task.request.set()
            self.w.store.run(
                "UPDATE jobs SET status=? WHERE id=? AND status='Running'",
                "Pausing" if state == "Paused" else "Cancelling",
                r["id"],
            )
        elif r["status"] in ("Queued", "Paused"):
            self.w.store.update(
                r["id"], status=state, ended=time.time() if state == "Cancelled" else None
            )
        self.refresh()

    def resume(self):
        r = self.selected()
        if r:
            plan = Plan(**json.loads(r["plan"]))
            if plan.account != self.w.account:
                return error(
                    self.w,
                    "Select "
                    + ("@" + plan.account if plan.account else "Guest")
                    + " in Settings, then resume this job.",
                )
            if plan.scheduled and self.w.store.get("hold"):
                return error(self.w, "Scheduling is suspended. Review the reason in Settings.")
            self.w.store.update(r["id"], status="Queued", ended=None)
            self.w.tick()

    def retry_job(self):
        r = self.selected()
        if r:
            plan = Plan(**json.loads(r["plan"]))
            plan.duplicate = "Skip existing"
            plan.scheduled = False
            retry = [
                tuple(x)
                for x in self.w.store.run("SELECT code,source FROM retries WHERE job=?", r["id"])
            ]
            if retry and parse(plan.target)[0] == "profile":
                plan.retry_posts = retry
                plan.limit = len(retry)
            self.w.enqueue(plan)


class Dashboard:
    def __init__(self, w):
        self.w = w
        self.version = 0
        self.stats = []
        self.new = lambda: w.go(1)
        banner = Banner()
        layout = QVBoxLayout(banner)
        layout.setContentsMargins(26, 21, 24, 21)
        layout.setSpacing(9)
        self.summary = label("", "muted")
        for widget in [
            label("YOUR ARCHIVE", "cyan"),
            label("Everything in one vault", "metric"),
            self.summary,
            row(
                button("New download", self.new, "primary", "plus"),
                button("View queue", lambda: w.go(2)),
                None,
            ),
        ]:
            layout.addWidget(widget)
        cards = row(gap=14)
        for i, (key, name) in enumerate(
            [
                ("Saved Profiles", "Profiles archived"),
                ("Media Library", "Images"),
                ("video", "Videos"),
                ("disk", "Storage used"),
            ]
        ):
            img = label()
            img.setPixmap(icon(key, [CYAN, PURPLE, "#79acff", "#67ddbd"][i], 22).pixmap(22, 22))
            value = label("0", "metric")
            self.stats.append(value)
            add(
                cards,
                (
                    add(
                        box(gap=10, pad=16, role="card"),
                        row(img, label(name, "muted"), None, gap=7),
                        value,
                    ),
                    1,
                ),
            )
        self.activity = box(gap=7)
        self.latest = box(True, 10)
        self.widget = scroll(
            add(
                box(gap=17),
                banner,
                cards,
                card(
                    row(
                        label("Recent activity", "section"),
                        None,
                        button("View history", lambda: w.go(5), "link", "arrow"),
                    ),
                    self.activity,
                ),
                card(
                    row(
                        label("Latest media", "section"),
                        None,
                        button("Open library", lambda: w.go(3), "link", "arrow"),
                    ),
                    self.latest,
                ),
                None,
            )
        )
        self.actions = button("Open folder", lambda: w.open_folder(w.defaults["root"]), symbol="folder")
        self.marker = None

    def refresh(self):
        store = self.w.store
        rows = list(store.run("SELECT * FROM jobs ORDER BY coalesce(ended,created) DESC LIMIT 4"))
        marker = (rows, store.one("PRAGMA data_version")[0], store.db.total_changes)
        if marker == self.marker:
            return
        self.marker = marker
        self.version += 1
        version = self.version
        stats = store.one(f"""SELECT count(distinct profile),sum(kind IN ('Photo','Thumbnail')),
                    sum(kind='Video'),sum(bytes) FROM files WHERE {VISIBLE}""")
        for i, value in enumerate(stats):
            self.stats[i].setText(size(value or 0) if i == 3 else f"{value or 0:,}")
        active, done = store.one(
            "SELECT count(CASE WHEN status='Running' THEN 1 END),count(CASE WHEN status='Completed' THEN 1 END) FROM jobs"
        )
        self.summary.setText(f"{active} active downloads    •    {done} completed downloads")
        for area in (self.activity, self.latest):
            while area.layout().count():
                item = area.layout().takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
        if not rows:
            add(
                self.activity,
                self.empty(
                    "Download History", "No download activity", "Your recent downloads will appear here."
                ),
            )
        for r in rows:
            add(
                self.activity,
                row(
                    label(r["profile"] or parse(r["target"])[1], "strong"),
                    None,
                    label(f"{r['media']} media files", "muted"),
                    label(local(r["created"]), "small"),
                    label(r["status"], "cyan" if r["status"] in DONE else "badge"),
                    gap=18,
                ),
            )
        media = list(store.run(f"SELECT * FROM files WHERE {VISIBLE} ORDER BY added DESC LIMIT 6"))
        if not media:
            add(
                self.latest,
                self.empty(
                    "Media Library",
                    "Your library is empty",
                    "Photos and videos appear here after your first download.",
                ),
            )
        for i, data in enumerate(media):
            cell = button(
                "",
                lambda i=i: Viewer(self.w, media.copy(), i).exec(),
                symbol="video" if data["kind"] == "Video" else "Media Library",
            )
            cell.setFixedHeight(98)
            cell.setMinimumWidth(60)
            cell.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            cell.setToolTip(data["profile"])
            add(self.latest, (cell, 1))

            def show(image, cell=cell):
                if self.version == version and not image.isNull():
                    cell.setIcon(QIcon(QPixmap.fromImage(image)))
                    cell.setIconSize(QSize(max(40, cell.width() - 24), 86))

            self.w.thumbs.request(data, show)
        if media and len(media) < 6:
            self.latest.layout().addStretch(6 - len(media))

    def empty(self, symbol, title, text):
        pic = label()
        pic.setPixmap(icon(symbol, "#78879f", 30).pixmap(30, 30))
        result = row(pic, add(box(gap=3), label(title, "strong"), label(text, "muted")), None, gap=16)
        result.layout().setContentsMargins(6, 8, 6, 9)
        return result
