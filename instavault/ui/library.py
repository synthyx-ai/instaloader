"""Paged media queries, asynchronous image decoding and local-only playback."""

import hashlib
import os
import subprocess
from pathlib import Path

from PySide6.QtCore import (
    QDate,
    QObject,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QIcon, QImage, QImageReader, QKeySequence, QPixmap, QShortcut
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QScrollArea,
    QSlider,
    QVBoxLayout,
)

from ..models import local, size
from .common import PURPLE, add, box, button, combo, error, icon, label, row
from .forms import calendar, check, stamp

VISIBLE = "missing=0 AND kind IN ('Photo','Video','Thumbnail')"


class Result(QObject):
    ready = Signal(object, object)

    def __init__(self, parent):
        super().__init__(parent)
        self.ready.connect(self.deliver, Qt.QueuedConnection)

    def deliver(self, callback, data):
        callback(data)


class Work(QRunnable):
    def __init__(self, signal, fn, callback):
        super().__init__()
        self.fn = fn
        self.signal = signal
        self.callback = callback

    def run(self):
        self.signal.ready.emit(self.callback, self.fn())


def decode(path, extent=0):
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    if extent and reader.size().isValid():
        reader.setScaledSize(reader.size().scaled(extent, extent, Qt.KeepAspectRatio))
    return reader.read()


class Thumbnails(QObject):
    """Only schedule visible cells. Decode a single video poster at a time."""

    def __init__(self, window):
        super().__init__(window)
        self.signal = Result(self)
        self.cache = window.cache
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(3)
        self.player = QMediaPlayer(self)
        self.sink = QVideoSink(self)
        self.player.setVideoSink(self.sink)
        self.sink.videoFrameChanged.connect(self.frame)
        self.videos = []
        self.active = None
        self.timeout = QTimer(self, singleShot=True, interval=6000)
        self.timeout.timeout.connect(self.advance)
        self.player.errorOccurred.connect(lambda *_: QTimer.singleShot(0, self.advance))

    def frame(self, frame):
        if self.active and frame.isValid():
            image = frame.toImage().scaled(380, 380, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            if not image.isNull():
                _path, dest, cb = self.active
                self.active = None
                image.save(str(dest), "JPG", 86)
                cb(image)
                QTimer.singleShot(0, self.advance)

    def advance(self):
        self.timeout.stop()
        self.active = None
        self.player.stop()
        if self.videos:
            self.active = self.videos.pop(0)
            self.player.setSource(QUrl.fromLocalFile(self.active[0]))
            self.timeout.start()
            self.player.play()
        else:
            self.player.setSource(QUrl())

    def request(self, item, callback):
        path = item["path"]
        key = hashlib.sha256((path + str(item["added"])).encode()).hexdigest()
        dest = self.cache / (key + ".jpg")

        def load():
            image = QImage(str(dest)) if dest.exists() else QImage()
            if image.isNull() and item["kind"] != "Video":
                image = decode(path, 380)
                if not image.isNull():
                    image.save(str(dest), "JPG", 86)
            return image

        def done(image):
            if image.isNull() and item["kind"] == "Video":
                self.videos.append((path, dest, callback))
                if not self.active:
                    self.advance()
            else:
                callback(image)

        self.pool.start(Work(self.signal, load, done))


class Library:
    page_size = 120

    def __init__(self, window):
        self.w = window
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search files or shortcodes")
        self.search.setClearButtonEnabled(True)
        self.profile = combo(["All profiles"])
        self.kind = combo(["All media", "Photos", "Videos"])
        self.sort = combo(["Recently added", "Newest published", "Oldest published", "Largest first"])
        self.favorite = check("Favorites", False)
        self.date = check("Published", False)
        self.start = calendar(QDate.currentDate().addMonths(-1))
        self.end = calendar(QDate.currentDate())
        self.zoom = QSlider(Qt.Horizontal)
        self.zoom.setRange(96, 310)
        self.zoom.setValue(174)
        self.zoom.setFixedWidth(120)
        self.list = QListWidget()
        self.list.setViewMode(QListWidget.IconMode)
        self.list.setResizeMode(QListWidget.Adjust)
        self.list.setMovement(QListWidget.Static)
        self.list.setUniformItemSizes(True)
        self.list.setWordWrap(False)
        self.list.setTextElideMode(Qt.ElideRight)
        self.list.itemActivated.connect(lambda _: self.open())
        self.zoom.valueChanged.connect(self.resize)
        self.list.verticalScrollBar().valueChanged.connect(self.visible)
        self.page = 0
        self.version = 0
        self.items = []
        self.requested = set()
        self.info = label("", "muted")
        self.prev = button("Previous", lambda: self.turn(-1))
        self.next = button("Next", lambda: self.turn(1))
        self.widget = add(
            box(gap=14),
            row((self.search, 1), self.profile, self.kind, self.sort),
            row(
                self.favorite,
                self.date,
                self.start,
                label("–"),
                self.end,
                None,
                label("Size", "muted"),
                self.zoom,
            ),
            (self.list, 1),
            row(self.info, None, self.prev, self.next),
        )
        self.timer = QTimer(window, singleShot=True, interval=220)
        self.timer.timeout.connect(self.reload)
        for signal in (
            self.search.textChanged,
            self.profile.currentIndexChanged,
            self.kind.currentIndexChanged,
            self.sort.currentIndexChanged,
            self.favorite.toggled,
            self.date.toggled,
            self.start.dateChanged,
            self.end.dateChanged,
        ):
            signal.connect(lambda *_: self.timer.start())
        self.resize()

    def resize(self):
        n = self.zoom.value()
        self.list.setIconSize(QSize(n, n))
        self.list.setGridSize(QSize(n + 24, n + 42))
        QTimer.singleShot(40, self.visible)

    def refresh(self):
        name = self.profile.currentText()
        self.profile.blockSignals(True)
        self.profile.clear()
        self.profile.addItem("All profiles")
        self.profile.addItems(
            [r[0] for r in self.w.store.run("SELECT DISTINCT profile FROM files ORDER BY profile")]
        )
        self.profile.setCurrentText(name)
        self.profile.blockSignals(False)
        self.reload()

    def turn(self, delta):
        self.page = max(0, self.page + delta)
        self.reload(False)

    def reload(self, reset=True):
        if reset:
            self.page = 0
        self.version += 1
        token = self.version
        self.requested.clear()
        self.list.clear()
        self.items = []
        self.info.setText("Reading library…")
        self.prev.setEnabled(False)
        self.next.setEnabled(False)
        query = "SELECT * FROM files WHERE " + VISIBLE
        params = []
        if self.profile.currentIndex() > 0:
            query += " AND profile=?"
            params.append(self.profile.currentText())
        if self.kind.currentIndex():
            query += " AND kind='Video'" if self.kind.currentIndex() == 2 else " AND kind!='Video'"
        if self.favorite.isChecked():
            query += " AND favorite=1"
        if self.date.isChecked():
            query += " AND published>=? AND published<?"
            params.extend([stamp(self.start), stamp(self.end, 1)])
        if self.search.text():
            query += " AND (path LIKE ? OR code LIKE ?)"
            params.extend(["%" + self.search.text() + "%"] * 2)
        query += (
            " ORDER BY "
            + ["added DESC", "published DESC", "published ASC", "bytes DESC"][self.sort.currentIndex()]
        )
        query += ",id DESC LIMIT ? OFFSET ?"
        params.extend([self.page_size + 1, self.page * self.page_size])

        def done(items):
            if token != self.version:
                return
            self.items = items[: self.page_size]
            for data in self.items:
                video = data["kind"] == "Video"
                text = ("★ " if data["favorite"] else "") + ("▶ " if video else "") + data["profile"]
                cell = QListWidgetItem(icon("video" if video else "Media Library", PURPLE, 52), text)
                cell.setToolTip(Path(data["path"]).name)
                self.list.addItem(cell)
            self.prev.setEnabled(self.page > 0)
            self.next.setEnabled(len(items) > self.page_size)
            self.info.setText(
                f"Page {self.page + 1}    •    {len(self.items)} files"
                if items
                else "No media matches this view."
            )
            self.list.scrollToTop()
            QTimer.singleShot(10, self.visible)

        self.w.thumbs.pool.start(
            Work(self.w.thumbs.signal, lambda: list(self.w.store.run(query, *params)), done)
        )

    def visible(self):
        token = self.version
        for i, data in enumerate(self.items):
            if i in self.requested:
                continue
            if not self.list.visualItemRect(self.list.item(i)).intersects(self.list.viewport().rect()):
                continue
            self.requested.add(i)

            def show(image, i=i):
                if token == self.version and not image.isNull():
                    self.list.item(i).setIcon(QIcon(QPixmap.fromImage(image)))

            self.w.thumbs.request(data, show)

    def open(self):
        if self.list.currentRow() >= 0:
            Viewer(self.w, self.items.copy(), self.list.currentRow()).exec()
            self.reload(False)


class Viewer(QDialog):
    def __init__(self, window, items, index):
        super().__init__(window)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.w, self.items, self.index = window, items, index
        self.resize(1060, 780)
        self.setMinimumSize(820, 480)
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.video = QVideoWidget()
        self.player.setVideoOutput(self.video)
        self.player.errorOccurred.connect(
            lambda *_: self.title.setText("Cannot play this file. Check codecs and file location.")
        )
        self.image = label()
        self.area = QScrollArea()
        self.area.setAlignment(Qt.AlignCenter)
        self.area.setWidget(self.image)
        self.title = label("", "muted", True)
        self.full = check("Actual size", False)
        self.full.toggled.connect(self.fit)
        self.slide = check("Slideshow", False)
        self.timer = QTimer(self, interval=5000)
        self.timer.timeout.connect(lambda: self.step(1))
        self.slide.toggled.connect(lambda checked: self.timer.start() if checked else self.timer.stop())
        self.fav = button("Favorite", self.favorite, symbol="star")
        self.seek = QSlider(Qt.Horizontal)
        self.seek.sliderMoved.connect(self.player.setPosition)
        self.player.durationChanged.connect(lambda ms: self.seek.setRange(0, ms))
        self.player.positionChanged.connect(self.seek.setValue)
        self.controls = row(button("Play / pause", self.toggle), (self.seek, 1))
        layout = QVBoxLayout(self)
        for w in (
            row(
                button("‹  Previous", lambda: self.step(-1)),
                button("Next  ›", lambda: self.step(1)),
                self.slide,
                None,
                self.full,
                self.fav,
            ),
            self.title,
            self.area,
            self.video,
            self.controls,
            row(
                button("Show in Explorer", self.explore),
                button("Copy path", self.copy),
                None,
                button("Delete", self.delete, "danger"),
                button("Close", self.accept),
            ),
        ):
            layout.addWidget(w, 1 if w in (self.area, self.video) else 0)
        for key, action in [
            ("Left", lambda: self.step(-1)),
            ("Right", lambda: self.step(1)),
            ("Space", self.toggle),
            ("Delete", self.delete),
            ("F", self.favorite),
        ]:
            QShortcut(QKeySequence(key), self, activated=action)
        self.finished.connect(lambda *_: self.release())
        self.token = 0
        self.show_item()

    def release(self):
        self.timer.stop()
        self.token += 1
        self.player.stop()
        self.player.setSource(QUrl())

    def step(self, delta):
        self.index = (self.index + delta) % len(self.items)
        self.show_item()

    def show_item(self):
        self.token += 1
        token = self.token
        self.player.stop()
        self.player.setSource(QUrl())
        self.pix = None
        self.image.clear()
        self.data = data = self.items[self.index]
        self.path = data["path"]
        self.setWindowTitle(Path(self.path).name + "   •   InstaVault")
        self.title.setText(
            f"@{data['profile']}    •    {local(data['published'])}    •    {size(data['bytes'])}    •    {self.index + 1} / {len(self.items)}"
        )
        self.fav.setText("Unfavorite" if data["favorite"] else "Favorite")
        video = data["kind"] == "Video"
        self.area.setVisible(not video)
        self.video.setVisible(video)
        self.controls.setVisible(video)
        self.full.setVisible(not video)
        if video:
            self.player.setSource(QUrl.fromLocalFile(self.path))
            self.player.play()
        else:

            def show(image):
                if token == self.token:
                    if image.isNull():
                        self.title.setText("Image missing or unreadable.")
                    else:
                        self.pix = QPixmap.fromImage(image)
                        self.fit()

            self.w.thumbs.pool.start(
                Work(self.w.thumbs.signal, lambda path=self.path: decode(path), show)
            )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()

    def fit(self):
        if getattr(self, "pix", None):
            pix = (
                self.pix
                if self.full.isChecked()
                else self.pix.scaled(
                    self.area.viewport().size(), Qt.KeepAspectRatio, Qt.SmoothTransformation
                )
            )
            self.image.setPixmap(pix)
            self.image.resize(pix.size())

    def favorite(self):
        new = 1 - self.data["favorite"]
        self.w.store.run("UPDATE files SET favorite=? WHERE id=?", new, self.data["id"])
        self.items[self.index] = self.data = dict(self.data, favorite=new)
        self.fav.setText("Unfavorite" if new else "Favorite")

    def toggle(self):
        if self.player.isPlaying():
            self.player.pause()
        elif self.data["kind"] == "Video":
            self.player.play()
        else:
            self.slide.toggle()

    def explore(self):
        subprocess.Popen(["explorer.exe", "/select,", os.path.normpath(self.path)])

    def copy(self):
        QApplication.clipboard().setText(self.path)

    def delete(self):
        self.slide.setChecked(False)
        if (
            QMessageBox.question(
                self,
                "Permanently delete file?",
                self.path,
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            != QMessageBox.Yes
        ):
            return
        self.release()
        try:
            Path(self.path).unlink(missing_ok=True)
        except OSError as exc:
            return error(self, exc)
        self.w.store.run("DELETE FROM files WHERE id=?", self.data["id"])
        self.items.pop(self.index)
        if self.items:
            self.step(0)
        else:
            self.accept()
