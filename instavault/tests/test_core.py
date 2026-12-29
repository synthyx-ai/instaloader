"""All service calls use temporary storage and synthetic responses."""

import io
import json
import pickle
import tempfile
import unittest
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import Mock, patch

import requests

import instaloader as ig
from instavault.database import Store
from instavault.models import DEFAULT, Plan, parse, safe, utc
from instavault.services.accounts import Client, Failure, Sessions, diagnose
from instavault.services.download import Download, Stop, assets, recent, timeline
from instavault.workers import execute


def post(n=42):
    return Obj(
        mediaid=n,
        shortcode=f"A{n}",
        date_utc=datetime.fromtimestamp(n, timezone.utc).replace(tzinfo=None),
        is_video=False,
        typename="GraphImage",
        url="image",
        caption="test",
    )


def response(data=b"\xff\xd8\xff\xdbphoto\xff\xd9"):
    resp = requests.Response()
    resp.status_code = 200
    resp.raw = io.BytesIO(data)
    resp.headers["Content-Length"] = str(len(data))
    return resp


class ParseAndFilter(unittest.TestCase):
    def test_targets(self):
        for text in [
            "User.Name",
            " @User.Name ",
            "www.instagram.com/user.name/?a=b",
            "https://instagram.com/user.name",
        ]:
            self.assertEqual(parse(text), ("profile", "user.name"))
        self.assertEqual(parse("https://instagram.com/p/B-C_23/?igsh=abc"), ("post", "B-C_23"))
        self.assertEqual(parse("https://www.instagram.com/a/reel/T0_-/"), ("reel", "T0_-"))

    def test_reject_invalid(self):
        for bad in (
            "@",
            "abc..d",
            "a.",
            "two words",
            "a" * 31,
            "../a",
            "instagram.com/accounts/login",
            "https://instagram.com.evil/test",
            "https://instagram.com@evil.com/p/123",
            "@@name",
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse(bad)

    def test_pins_and_bounded_limit(self):
        fetched = []

        def source():
            for n in [4, 3, 1, *range(100, 4, -1)]:
                fetched.append(n)
                yield post(n)

        selected = list(islice(recent(source()), 10))
        self.assertEqual([p.mediaid for p in selected], list(range(100, 90, -1)))
        self.assertEqual(len(fetched), 13)

    def test_utc_range(self):
        items = recent(map(post, [1, 12, 11, 10, 9, 8, 7]), 9, 12)
        self.assertEqual([i.mediaid for i in items], [11, 10, 9])
        self.assertEqual(utc(datetime(1970, 1, 1)), 0)

    def test_merge_unique(self):
        streams = [[(post(10), "Reels"), (post(7), "Reels")], [(post(10), "Feed"), (post(8), "Feed")]]
        self.assertEqual([(p.mediaid, s) for p, s in timeline(streams, 2)], [(10, "Reels"), (8, "Feed")])

    def test_selection(self):
        p = post()
        self.assertFalse(list(assets(p, "Feed", ["Videos"])))
        p.typename = "GraphSidecar"
        p.get_sidecar_nodes = lambda: [
            Obj(is_video=False, display_url="a"),
            Obj(is_video=True, video_url="b", display_url="c"),
        ]
        self.assertFalse(list(assets(p, "Feed", ["Photos", "Videos"])))
        self.assertEqual(
            [i[2] for i in assets(p, "Feed", ["Carousel media", "Videos", "Video thumbnails"])],
            ["Video", "Thumbnail"],
        )
        self.assertEqual([i[0] for i in assets(p, "Feed", ["Carousel media"])], [1, 2])

    def test_paths(self):
        p = Plan("one", months=True, pattern="{username}_{shortcode}_{position}")
        self.assertEqual(
            p.path("one", "Reels", 0, "AB", 1, 2, ".mp4"),
            Path(DEFAULT["root"]) / "one" / "Reels" / "1970" / "01" / "one_AB_2.mp4",
        )
        self.assertEqual(safe("CON"), "_CON")
        for template in ("../name", "{id.__class__}", "{foo}", ""):
            with self.assertRaises(ValueError):
                Plan("one", pattern=template).validate()


class Temporary(unittest.TestCase):
    def setUp(self):
        network = patch(
            "requests.sessions.Session.request", side_effect=AssertionError("Unexpected network")
        )
        network.start()
        self.addCleanup(network.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root)
        self.addCleanup(self.store.db.close)
        self.plan = Plan("test_user", root=str(self.root / "files"), selection=["Photos"])
        self.job = self.store.enqueue(self.plan)
        self.sessions = Sessions(self.root, self.root / "empty")
        self.client = Client(self.sessions)
        self.profile = Obj(
            username="test_user", userid=42, is_private=False, mediacount=1, get_posts=lambda: [post()]
        )
        self.loader = Mock()
        self.loader.context.get_raw.side_effect = lambda _: response()

    def download(self, check=lambda: None):
        self.engine = Download(self.store, self.job, self.plan, check)
        with patch("instavault.services.download.resolve", return_value=(self.profile, None)):
            return self.engine.run(self.loader)

    def test_persistence(self):
        self.store.set("defaults", DEFAULT)
        self.store.update(self.job, status="Running")
        copy = Store(self.root)
        self.addCleanup(copy.db.close)
        copy.recover()
        self.assertEqual(copy.get("defaults"), DEFAULT)
        row = copy.one("SELECT * FROM jobs")
        self.assertEqual(row["status"], "Paused")
        self.assertEqual(Plan(**json.loads(row["plan"])), self.plan)

    def test_duplicate_and_repair(self):
        self.assertEqual(self.download(), "Completed")
        self.assertEqual(self.download(), "Up to date")
        self.assertEqual(self.loader.context.get_raw.call_count, 1)
        file = Path(self.store.one("SELECT path FROM files")[0])
        file.unlink()
        self.assertEqual(self.download(), "Completed")
        self.assertTrue(file.exists())
        self.assertEqual(self.store.one("SELECT count(*) FROM files")[0], 1)

    def test_no_overwrite(self):
        self.download()
        self.plan.duplicate = "Keep another copy"
        self.download()
        self.assertEqual(len(list(self.root.rglob("*.jpg"))), 2)

    def test_incremental(self):
        self.download()
        self.plan.incremental = True
        self.assertEqual(self.download(), "No new items")
        self.assertEqual(self.loader.context.get_raw.call_count, 1)

    def test_cancel_during_lookup(self):
        engine = Download(self.store, self.job, self.plan, lambda: None)
        with patch("instavault.services.download.resolve", side_effect=Stop), self.assertRaises(Stop):
            engine.run(self.loader)

    def test_cancel_in_transfer(self):
        self.engine = Download(self.store, self.job, self.plan, lambda: None)
        self.engine.progress = Mock(side_effect=Stop)
        with (
            patch("instavault.services.download.resolve", return_value=(self.profile, None)),
            self.assertRaises(Stop),
        ):
            self.engine.run(self.loader)
        self.assertFalse(list(self.root.rglob("*.part")))
        self.assertFalse(self.store.one("SELECT 1 FROM files"))
        self.assertFalse(self.store.one("SELECT 1 FROM marks"))

    def test_invalid_or_truncated_media(self):
        for data in [b"", b"<html>", b"\xff\xd8\xffshort"]:
            resp = response(data)
            resp.headers["Content-Length"] = "999"
            self.loader.context.get_raw.side_effect = lambda _, resp=resp: resp
            with self.assertRaises(Failure):
                self.download()
            self.assertFalse(list(self.root.rglob("*.jpg")))
            self.assertEqual(self.engine.stats["failed"], 1)

    def test_same_size_corruption(self):
        self.store.set("defaults", {"hashes": True})
        self.download()
        row = self.store.one("SELECT * FROM files")
        self.assertEqual(len(row["sha256"]), 64)
        Path(row["path"]).write_bytes(b"x" * row["bytes"])
        self.assertEqual(self.download(), "Completed")
        self.assertEqual(len(list(self.root.rglob("*.jpg"))), 2)

    def test_failed_shortcode_retry(self):
        self.profile.get_posts = lambda: [post(42), post(41)]
        self.loader.context.get_raw.side_effect = [response(b"not an image"), response()]
        with self.assertRaises(Failure):
            self.download()
        retry = [tuple(r) for r in self.store.run("SELECT code,source FROM retries")]
        self.assertEqual(retry, [("A42", "Feed")])
        self.plan.retry_posts = retry
        self.profile.get_posts = Mock(side_effect=AssertionError())
        self.loader.context.get_raw.side_effect = lambda _: response()
        with patch.object(ig.Post, "from_shortcode", return_value=post(42)):
            self.assertEqual(self.download(), "Completed")
        self.assertEqual(self.engine.stats["posts"], 1)

    def test_existing_mixed_job_uses_feed_without_extra_tab(self):
        raw = json.loads(self.store.one("SELECT plan FROM jobs")[0])
        raw.pop("reels_tab", None)
        raw.update(account="tester", selection=["Photos", "Videos", "Reels", "Carousel media"])
        self.plan = Plan(**raw)
        clip = post(44)
        clip.typename = "GraphVideo"
        clip.is_video = True
        clip.video_url = "clip"
        clip._node = {"iphone_struct": {"product_type": "clips"}}
        self.profile.get_posts = lambda: [clip, post()]
        self.profile.get_reels = Mock(side_effect=ig.AbortDownloadException("feedback_required"))
        self.loader.context.get_raw.side_effect = lambda url: (
            response(b"0000ftypisom") if url == "clip" else response()
        )
        self.assertEqual(self.download(), "Completed")
        self.profile.get_reels.assert_not_called()
        self.assertEqual(self.engine.stats["media"], 2)
        self.assertEqual(self.store.one("SELECT source FROM files WHERE kind='Video'")[0], "Reels")

    def test_tab_restriction_stops_without_fallback(self):
        self.plan.account = "tester"
        self.plan.selection.append("Reels")
        self.plan.reels_tab = True
        self.profile.get_reels = Mock(
            side_effect=ig.AbortDownloadException("feedback_required sessionid=private")
        )
        with self.assertRaises(Failure) as result:
            self.download()
        issue = result.exception
        self.assertTrue(issue.hold)
        self.assertFalse(issue.revalidate)
        self.assertIn("feedback_required", issue.detail)
        self.assertNotIn("private", issue.detail)
        self.assertNotIn("challenge", str(issue))
        self.loader.context.get_raw.assert_not_called()
        self.assertFalse(self.store.one("SELECT 1 FROM marks"))

    def test_explicit_challenge_still_blocks(self):
        issue = diagnose(ig.AbortDownloadException("400 challenge_required"))
        self.assertTrue(issue.hold and issue.revalidate)
        self.assertIn("verification", str(issue))

    def test_reel_failure_preserves_timeline(self):
        self.plan.account = "tester"
        self.plan.selection.append("Reels")
        self.plan.reels_tab = True
        self.profile.get_reels = Mock(side_effect=KeyError())
        with self.assertRaises(Failure):
            self.download()
        self.assertEqual(self.engine.stats["media"], 1)
        self.assertFalse(self.store.one("SELECT 1 FROM marks"))

    def test_private(self):
        self.profile.is_private = True
        self.profile.get_posts = list
        with self.assertRaisesRegex(Failure, "Private"):
            self.download()

    def test_scheduler(self):
        self.store.save_profile("alpha", "", "", "", 24, "test_login")
        self.store.run("UPDATE profiles SET due=0")
        self.store.set("hold", "challenge")
        self.store.schedule(DEFAULT)
        self.assertEqual(self.store.one("SELECT count(*) FROM jobs")[0], 1)
        self.store.set("hold", "")
        self.store.schedule(DEFAULT)
        self.store.schedule(DEFAULT)
        row = self.store.one("SELECT * FROM jobs WHERE target='alpha'")
        self.assertTrue(json.loads(row["plan"])["incremental"])
        self.assertEqual(self.store.one("SELECT count(*) FROM jobs")[0], 2)

    def test_rate_suspends(self):
        task = Obj(check=lambda: None)
        self.client.connect = Mock(side_effect=ig.TooManyRequestsException("secret"))
        state = execute(task, self.store, self.client, self.job, self.plan)
        self.assertEqual(state, "Failed")
        self.assertIn("429", self.store.get("hold"))
        self.assertNotIn("secret", str([tuple(r) for r in self.store.run("SELECT * FROM events")]))

    def test_fork_profile_responses(self):
        for sample, message in [([], "incomplete"), ([{"xig_user_by_username": None}], "unavailable")]:
            with patch.object(ig.InstaloaderContext, "get_page_data", return_value=sample):
                loader = self.client.create()
                with self.assertRaisesRegex(Failure, message):
                    ig.Profile.from_username(loader.context, "not_a_real_query")
        with (
            patch.object(
                ig.InstaloaderContext, "get_page_data", side_effect=ig.QueryReturnedNotFoundException()
            ),
            self.assertRaisesRegex(Failure, "404"),
        ):
            ig.Profile.from_username(self.client.create().context, "fake")

    def test_actual_fork_timeline(self):
        loader = self.client.create()
        ctx = loader.context
        ctx.username = "tester"
        data = {"username": "test_user", "pk": "123", "is_private": False, "media_count": 1}
        ctx.get_page_data = lambda path: [{"xig_user_by_username": data}]
        media = {
            "code": "AB",
            "pk": 345,
            "media_type": 1,
            "taken_at": 100,
            "caption": {"text": "hi"},
            "image_versions2": {"candidates": [{"url": "image"}]},
        }
        ctx.doc_id_graphql_query = lambda *a, **kw: {
            "data": {
                "user": data,
                "xdt_api__v1__feed__user_timeline_graphql_connection": {"edges": [{"node": media}]},
            }
        }
        ctx.get_raw = lambda _: response()
        self.plan.account = "tester"
        self.plan.selection += ["JSON metadata", "Captions"]
        engine = Download(self.store, self.job, self.plan, lambda: None)
        self.assertEqual(engine.run(loader), "Completed")
        self.assertEqual(engine.stats["saved"], 3)
        self.assertEqual(engine.stats["media"], 1)

    def test_session_validation(self):
        self.loader.test_login.return_value = None
        self.loader.context.issue = None
        with self.assertRaisesRegex(Failure, "expired"):
            self.client.validate(self.loader, "test")
        self.loader.test_login.return_value = "test"
        self.assertEqual(self.client.validate(self.loader, "test"), "test")

    def test_local_session_formats(self):
        self.sessions.external.mkdir()
        path = self.sessions.external / "session-test"
        fake = {"csrftoken": "fake", "sessionid": "synthetic"}
        path.write_bytes(pickle.dumps(fake))
        self.sessions.load(self.loader, "test")
        self.loader.load_session.assert_called_once_with("test", fake)
        self.loader.save_session.return_value = fake
        self.sessions.save(self.loader, "test")
        self.assertNotIn(b"synthetic", self.sessions.available()["test"].read_bytes())
        self.sessions.load(self.loader, "test")
        self.sessions.forget("test")
        self.assertTrue(path.exists())
        path.write_bytes(pickle.dumps(Obj()))
        with self.assertRaises(Failure):
            self.sessions.load(self.loader, "test")

    def test_2fa_flow(self):
        self.loader.login.side_effect = ig.TwoFactorAuthRequiredException()
        self.loader.test_login.return_value = "test"
        self.loader.context.issue = None
        self.client.create = lambda: self.loader
        self.sessions.save = Mock()
        self.assertIsNone(self.client.login("test", "password"))
        self.assertEqual(self.client.login("test", "code", True), "test")
        self.loader.two_factor_login.assert_called_once_with("code")

    def test_diagnostics(self):
        for exc, message in [
            (ig.ConnectionException("401"), "401"),
            (ig.ConnectionException("403"), "403"),
            (ig.LoginException("checkpoint"), "verification"),
            (ig.ProfileNotExistsException(), "unavailable"),
            (ig.PrivateProfileNotFollowedException(), "Private"),
            (ValueError(), "unknown"),
            (ig.BadResponseException(), "Incomplete"),
            (KeyError(), "API"),
            (requests.Timeout(), "Network"),
        ]:
            exc.args = (str(exc) + " sessionid=secret",)
            result = diagnose(exc)
            self.assertIn(message, str(result))
            self.assertNotIn("secret", str(result) + result.detail)
