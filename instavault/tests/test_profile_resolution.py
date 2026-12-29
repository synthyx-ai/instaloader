"""Exercise the fork's real profile parser and timeline on synthetic page responses."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import instaloader as ig
from instavault.database import Store
from instavault.models import Plan
from instavault.services.accounts import Client, Failure, diagnose, preview, resolve
from instavault.services.download import Download
from instavault.tests.test_core import response


def public_page(user):
    body = {"__bbox": {"result": {"data": {"xig_user_by_username": user}}}}
    return '<script type="application/json">' + json.dumps(body) + "</script>"


def signed_page(*ids):
    entries = [{"page_logging": {"name": "anotherPage", "params": {"profile_id": "111"}}}]
    for value in ids:
        entries.append({"page_logging": {"params": {"profile_id": value}, "name": "profilePage"}})
    return "<html><script>" + json.dumps(entries) + "</script></html>"


class ProfileResolution(unittest.TestCase):
    def setUp(self):
        network = patch(
            "requests.sessions.Session.request", side_effect=AssertionError("Unexpected network")
        )
        network.start()
        self.addCleanup(network.stop)
        self.loader = Client(None).create()
        self.ctx = self.loader.context
        self.ctx.username = "viewer"
        self.target = ("profile", "sample")
        self.user = {
            "username": "Sample",
            "pk": "222",
            "is_private": False,
            "media_count": 1,
            "full_name": "Synthetic User",
        }
        self.ctx._get_page = Mock(side_effect=[public_page(None), signed_page("222", 222)])
        self.ctx.doc_id_graphql_query = Mock(return_value={"data": {"user": self.user}})
        self.ctx.get_raw = Mock(side_effect=lambda _: response())

    def test_preview_signed_in_after_null_public_user(self):
        info = preview(self.loader, self.target)
        self.assertEqual(info["username"], "sample")
        self.assertEqual(info["full_name"], "Synthetic User")
        self.assertEqual(info["mediacount"], 1)
        public, signed = self.ctx._get_page.call_args_list
        self.assertIsNot(public.args[0], self.ctx._session)
        self.assertIs(signed.args[0], self.ctx._session)
        self.assertEqual(signed.args[1], "sample/")
        query = self.ctx.doc_id_graphql_query
        self.assertEqual(query.call_count, 1)
        self.assertEqual(query.call_args.args[1]["id"], "222")
        self.assertTrue(query.call_args.kwargs["web_api"])

    def test_archive_after_missing_public_pk(self):
        self.ctx._get_page.side_effect = [
            public_page({"id": "789", "username": "sample"}),
            signed_page("222"),
        ]
        media = {
            "code": "AB",
            "pk": 345,
            "media_type": 1,
            "taken_at": 100,
            "caption": None,
            "image_versions2": {"candidates": [{"url": "image"}]},
        }
        self.ctx.doc_id_graphql_query.side_effect = [
            {"data": {"user": self.user}},
            {
                "data": {
                    "xdt_api__v1__feed__user_timeline_graphql_connection": {"edges": [{"node": media}]}
                }
            },
        ]
        with tempfile.TemporaryDirectory() as base:
            store = Store(Path(base))
            try:
                plan = Plan("sample", account="viewer", root=base)
                engine = Download(store, store.enqueue(plan), plan, lambda: None)
                self.assertEqual(engine.run(self.loader), "Completed")
                row = store.one("SELECT profile,pid,path FROM files")
                self.assertEqual((row["profile"], row["pid"]), ("sample", "222"))
                self.assertTrue(Path(row["path"]).is_file())
                self.assertEqual(self.ctx.doc_id_graphql_query.call_count, 2)
            finally:
                store.db.close()

    def test_public_success_no_extra_lookup(self):
        self.ctx._get_page.side_effect = [public_page(self.user)]
        profile, _ = resolve(self.loader, *self.target)
        self.assertEqual(profile.userid, 222)
        self.assertEqual(self.ctx._get_page.call_count, 1)
        self.ctx.doc_id_graphql_query.assert_not_called()

    def test_guest_does_not_use_fallback(self):
        self.ctx.username = None
        with self.assertRaises(Failure):
            resolve(self.loader, *self.target)
        self.assertEqual(self.ctx._get_page.call_count, 1)
        self.ctx.doc_id_graphql_query.assert_not_called()

    def test_public_404_can_resolve_in_session(self):
        self.ctx._get_page.side_effect = [ig.QueryReturnedNotFoundException("404"), signed_page(222)]
        self.assertEqual(resolve(self.loader, *self.target)[0].userid, 222)

    def test_ambiguous_or_missing_identity(self):
        for html in (
            signed_page(),
            signed_page("222", "333"),
            signed_page("abc"),
            '{"page_logging":invalid}',
        ):
            with self.subTest(html=html):
                self.ctx._get_page.side_effect = [public_page(None), html]
                with self.assertRaisesRegex(Failure, "did not identify"):
                    resolve(self.loader, *self.target)
        self.ctx.doc_id_graphql_query.assert_not_called()

    def test_wrong_username_or_id_rejected(self):
        for changed in ({"username": "other"}, {"pk": "999"}):
            with self.subTest(changed=changed):
                self.ctx.profile_id_cache.clear()
                self.ctx._get_page.side_effect = [public_page(None), signed_page(222)]
                self.ctx.doc_id_graphql_query.return_value = {"data": {"user": self.user | changed}}
                with self.assertRaisesRegex(Failure, "identity mismatch"):
                    resolve(self.loader, *self.target)
        self.ctx.get_raw.assert_not_called()

    def test_no_retry_after_access_or_rate_error(self):
        for err in (
            ig.AbortDownloadException("challenge_required"),
            ig.ConnectionException("403 Forbidden"),
            ig.TooManyRequestsException("429"),
            ig.LoginRequiredException(),
        ):
            with self.subTest(err=type(err)):
                self.ctx._get_page.reset_mock()
                self.ctx._get_page.side_effect = err
                with self.assertRaises(type(err)) as raised:
                    resolve(self.loader, *self.target)
                self.assertTrue(diagnose(raised.exception).hold)
                self.assertEqual(self.ctx._get_page.call_count, 1)
        self.ctx.doc_id_graphql_query.assert_not_called()

    def test_private_access_stays_enforced(self):
        self.user.update(is_private=True, friendship_status={"following": False})
        profile, _ = resolve(self.loader, *self.target)
        with self.assertRaises(ig.PrivateProfileNotFollowedException):
            profile.get_posts()
        self.ctx.get_raw.assert_not_called()

    def test_signed_in_page_challenge_propagates(self):
        self.ctx._get_page.side_effect = [
            public_page(None),
            ig.AbortDownloadException("challenge_required"),
        ]
        with self.assertRaises(ig.AbortDownloadException) as raised:
            resolve(self.loader, *self.target)
        self.assertTrue(diagnose(raised.exception).hold)
        self.ctx.doc_id_graphql_query.assert_not_called()
