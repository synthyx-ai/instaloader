import gc
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from instavault.main import Window
from instavault.models import Plan
from instavault.tests.test_core import post, response
from instavault.ui.library import Viewer


class SourceLaunch(unittest.TestCase):
    def test_isolated_startup(self):
        with tempfile.TemporaryDirectory() as root:
            code = (
                "from PySide6.QtCore import QTimer; from PySide6.QtWidgets import QApplication; "
                "from instavault.main import main, Window; show=Window.show; "
                "Window.show=lambda w:(show(w), QTimer.singleShot(200, w.close)); "
                "raise SystemExit(main())"
            )
            subprocess.run(
                [sys.executable, "-c", code],
                check=True,
                timeout=20,
                cwd=Path(__file__).resolve().parents[2],
                env=dict(os.environ, LOCALAPPDATA=root, QT_QPA_PLATFORM="offscreen"),
            )
            self.assertTrue((Path(root) / "Synthyx" / "InstaVault" / "archive.sqlite3").is_file())


class Desktop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")

    def wait_for(self, fn):
        deadline = time.monotonic() + 5
        while not fn() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.02)
        self.assertTrue(fn())

    def setUp(self):
        network = patch(
            "requests.sessions.Session.request", side_effect=AssertionError("Unexpected network")
        )
        network.start()
        self.addCleanup(network.stop)
        self.errors = []
        hook = patch.object(sys, "excepthook", lambda kind, value, trace: self.errors.append(str(value)))
        hook.start()
        self.addCleanup(hook.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.w = Window(self.root, self.root / "no-sessions")
        self.w.defaults["notify"] = False
        self.w.tray.hide()
        self.w.setAttribute(Qt.WA_DontShowOnScreen)
        self.w.show()

    def tearDown(self):
        self.w.close()
        self.w.store.db.close()
        self.w.deleteLater()
        self.app.processEvents()
        gc.collect()
        self.tmp.cleanup()
        self.assertFalse(self.errors)

    def test_pages(self):
        for i in range(7):
            self.w.nav[i].click()
            self.assertEqual(self.w.stack.currentIndex(), i)
            self.app.processEvents()
        self.wait_for(lambda: "No media" in self.w.library.info.text())
        self.w.settings.options.select(["Photos"])
        self.w.settings.save()
        self.assertEqual(self.w.store.get("defaults")["selection"], ["Photos"])

    @unittest.skipUnless(shutil.which("ffmpeg"), "Optional local video test requires ffmpeg")
    def test_local_video(self):
        path = self.root / "test.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=blue:s=320x180:d=2",
                "-pix_fmt",
                "yuv420p",
                "-c:v",
                "libx264",
                str(path),
            ],
            check=True,
            timeout=20,
        )
        self.w.store.index("fixture", 2, "AB", "sample", 1, 0, 1, path, "Video", "Videos")
        self.w.go(3)
        self.wait_for(lambda: self.w.library.list.count() == 1)
        self.wait_for(lambda: len(list(self.w.cache.glob("*.jpg"))) == 1)
        viewer = Viewer(self.w, self.w.library.items.copy(), 0)
        viewer.setAttribute(Qt.WA_DontShowOnScreen)
        viewer.show()
        self.wait_for(lambda: viewer.player.position() > 0)
        viewer.toggle()
        self.assertFalse(viewer.player.isPlaying())
        viewer.close()

    def test_active_pause_resume_cancel(self):
        w = self.w
        w.go(1)
        w.new.target.setText("sample")
        w.new.options.root.setText(str(self.root / "downloads"))

        def pending(name, check):
            for _ in range(200):
                check()
                time.sleep(0.01)
            raise AssertionError("Control was not applied")

        with patch.object(w.client, "connect", side_effect=pending):
            w.new.submit()
            w.queue.pause.click()
            self.wait_for(lambda: w.task is None)
            w.queue.refresh()
            self.assertEqual(w.queue.selected()["status"], "Paused")
            w.queue.start.click()
            w.queue.cancel.click()
            self.wait_for(lambda: w.task is None)
            w.queue.refresh()
            self.assertEqual(w.queue.selected()["status"], "Cancelled")

    def test_legacy_reels_failure_retry(self):
        w = self.w
        w.account = "tester"
        message = "Login challenge. Complete verification in Instagram before retrying."
        w.store.set("hold", message)
        job = w.store.enqueue(Plan("sample", w.account, root=str(self.root / "files")))
        data = json.loads(w.store.one("SELECT plan FROM jobs WHERE id=?", job)[0])
        data.pop("reels_tab")
        w.store.update(
            job,
            plan=json.dumps(data),
            status="Failed",
            ended=time.time(),
            detail="Reels tab • AbortDownloadException",
            message=message,
        )
        w.go(2)
        self.assertEqual(w.queue.retry.text(), "Retry feed only")
        self.assertIn("earlier build", w.queue.info.text())
        loader = w.client.create()
        profile = Obj(username="sample", userid=9, get_posts=lambda: [post()])
        with (
            patch.object(w.client, "connect", return_value=loader),
            patch("instavault.services.download.resolve", return_value=(profile, None)),
            patch.object(loader.context, "get_raw", side_effect=lambda url: response()),
        ):
            w.queue.retry.click()
            self.wait_for(lambda: w.task is None)
        self.assertEqual(w.store.one("SELECT status FROM jobs ORDER BY id DESC")[0], "Completed")
        self.assertEqual(w.store.get("hold"), message)
        self.assertIn("Authenticated", w.state.text())

    def test_queue_library_preview(self):
        w = self.w
        path = self.root / "test.jpg"
        image = QImage(160, 110, QImage.Format_RGB32)
        image.fill(Qt.blue)
        image.save(str(path))
        profile = Obj(
            username="test_user", userid=42, is_private=False, mediacount=1, get_posts=lambda: [post()]
        )
        w.go(1)
        w.new.target.setText("@test_user")
        w.new.options.root.setText(str(self.root / "downloads"))
        w.new.options.select(["Photos"])
        with (
            patch("instavault.services.download.resolve", return_value=(profile, None)),
            patch(
                "instaloader.InstaloaderContext.get_raw",
                side_effect=lambda url: response(path.read_bytes()),
            ),
        ):
            w.new.submit(True)
            self.assertEqual(w.queue.selected()["status"], "Paused")
            w.queue.start.click()
            self.wait_for(lambda: w.task is None)
            w.queue.refresh()
            self.assertEqual(w.queue.selected()["status"], "Completed")
            self.assertEqual(w.queue.selected()["media"], 1)
        w.go(0)
        self.assertEqual(w.pages[0].stats[1].text(), "1")
        w.go(3)
        self.wait_for(lambda: w.library.list.count() == 1)
        self.wait_for(lambda: len(list(w.cache.glob("*.jpg"))) == 1)
        viewer = Viewer(w, w.library.items.copy(), 0)
        viewer.setAttribute(Qt.WA_DontShowOnScreen)
        viewer.show()
        self.wait_for(lambda: viewer.pix is not None)
        viewer.favorite()
        viewer.step(1)
        viewer.close()
        self.assertEqual(w.store.one("SELECT favorite FROM files")[0], 1)
        w.go(2)
        w.queue.clear()
        self.assertFalse(w.queue.rows)
        w.go(5)
        self.assertTrue(w.pages[5].rows)
