"""Offline regression tests for Profile.from_username() with a limited public page."""

import json
import unittest
from unittest.mock import Mock

from instaloader import (AbortDownloadException, InstaloaderContext, PrivateProfileNotFollowedException,
                         Profile, ProfileNotExistsException, QueryReturnedNotFoundException)


def profile_page(profile_id):
    return json.dumps({"page_logging": {"params": {"profile_id": profile_id}, "name": "profilePage"}})


class ProfileLookupTest(unittest.TestCase):
    def setUp(self):
        self.context = InstaloaderContext(sleep=False, quiet=True)
        self.addCleanup(self.context.close)
        self.context.username = "viewer"
        self.context.get_page_data = Mock(return_value=[{"xig_user_by_username": None}])
        self.context._get_page = Mock(return_value=profile_page("123"))
        self.user = {"username": "example", "pk": 123}
        self.context.doc_id_graphql_query = Mock(return_value={"data": {"user": self.user}})

    def test_public_lookup_needs_no_fallback(self):
        self.context.get_page_data.return_value = [{"xig_user_by_username": self.user}]
        self.assertEqual(Profile.from_username(self.context, "example").userid, 123)
        self.context._get_page.assert_not_called()
        self.context.doc_id_graphql_query.assert_not_called()

    def test_no_session(self):
        self.context.username = None
        with self.assertRaises(ProfileNotExistsException):
            Profile.from_username(self.context, "example")
        self.context._get_page.assert_not_called()

    def test_signed_in_lookup_can_read_first_post(self):
        self.user["is_private"] = False
        post = {"pk": 456, "code": "HI", "media_type": 1, "taken_at": 100, "has_liked": False, "like_count": 0}
        timeline = {"edges": [{"node": post}]}
        self.context.doc_id_graphql_query.side_effect = [
            {"data": {"user": self.user}},
            {"data": {"xdt_api__v1__feed__user_timeline_graphql_connection": timeline}},
        ]
        profile = Profile.from_username(self.context, "example")
        self.assertEqual(next(profile.get_posts()).mediaid, 456)

    def test_signed_in_lookup_preserves_private_access_check(self):
        self.context._get_page.return_value = profile_page(123) + profile_page("123")
        self.user.update(is_private=True, friendship_status={"following": False})
        profile = Profile.from_username(self.context, "Example")
        self.context._get_page.assert_called_once_with(self.context._session, "example/")
        self.assertEqual(profile.userid, 123)
        with self.assertRaises(PrivateProfileNotFollowedException):
            profile.get_posts()
        self.context.doc_id_graphql_query.assert_called_once()
        self.assertEqual(self.context.doc_id_graphql_query.call_args.args[1]["id"], "123")

    def test_unusable_page_id(self):
        for page in ("", profile_page("invalid"), profile_page(123) + profile_page(456)):
            with self.subTest(page=page):
                self.context.doc_id_graphql_query.reset_mock()
                self.context._get_page.return_value = page
                with self.assertRaises(ProfileNotExistsException):
                    Profile.from_username(self.context, "example")
                self.context.doc_id_graphql_query.assert_not_called()

    def test_inconsistent_metadata(self):
        for user in ({"username": "other", "pk": 123}, {"username": "example", "pk": 456},
                     {"username": "example"}, {"pk": 123}):
            with self.subTest(user=user):
                self.context.doc_id_graphql_query.return_value = {"data": {"user": user}}
                with self.assertRaises(ProfileNotExistsException):
                    Profile.from_username(self.context, "example")

    def test_signed_in_page_not_found(self):
        self.context._get_page.side_effect = QueryReturnedNotFoundException()
        with self.assertRaises(ProfileNotExistsException):
            Profile.from_username(self.context, "example")
        self.context.doc_id_graphql_query.assert_not_called()

    def test_login_challenge_propagates(self):
        self.context._get_page.side_effect = AbortDownloadException("challenge_required")
        with self.assertRaises(AbortDownloadException):
            Profile.from_username(self.context, "example")
        self.context.doc_id_graphql_query.assert_not_called()
