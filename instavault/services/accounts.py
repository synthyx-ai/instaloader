"""Per-user Windows sessions and an Instaloader adapter with safe diagnostics."""

import ctypes as ct
import json
import os
import pickle
import re
import time

import requests

import instaloader as ig

from ..models import username


class Failure(Exception):
    def __init__(self, message, detail="", hold=False, *, revalidate=False):
        self.revalidate = revalidate
        super().__init__(message)
        self.detail, self.hold = detail, hold


class MissingPublicIdentity(Failure):
    """A public profile page did not supply a usable identity."""


def diagnose(exc, phase="Profile lookup"):
    """Allowlist diagnostic text. Upstream errors may embed credentials, URLs or JSON."""
    if isinstance(exc, Failure):
        return exc
    chain = []
    while exc and exc not in chain:
        chain.append(exc)
        exc = exc.__cause__ or exc.__context__
    raw = " ".join(map(str, chain)).lower()
    detail = phase + " • " + " → ".join(type(e).__name__ for e in chain)

    def has(*classes):
        return any(isinstance(e, classes) for e in chain)

    def code(n):
        return bool(re.search(r"(?<!\d)" + str(n) + r"(?!\d)", raw)) or any(
            getattr(getattr(e, "response", None), "status_code", None) == n for e in chain
        )

    if "feedback_required" in raw:
        return Failure(
            "Instagram restricted this request. Check Instagram for notices and wait before retrying.",
            detail + " • feedback_required",
            True,
        )
    if re.search(r"\b(challenge_required|checkpoint_required|checkpoint|challenge)\b", raw):
        return Failure(
            "Instagram requested verification. Complete the prompt in Instagram before retrying.",
            detail + " • login challenge",
            True,
            revalidate=True,
        )
    if (
        has(ig.TooManyRequestsException)
        or code(429)
        or "rate limit" in raw
        or "please wait a few minutes" in raw
    ):
        return Failure(
            "Rate limited (429). Wait before retrying and resume scheduling manually.", detail, True
        )
    if code(401):
        return Failure(
            "HTTP 401 • Authentication rejected. Validate or sign in again.",
            detail,
            True,
            revalidate=True,
        )
    if has(ig.PrivateProfileNotFollowedException):
        return Failure("Private profile. Use an account with approved access.", detail)
    if has(ig.LoginRequiredException) or any(
        x in raw for x in ("logged out", "login_required", "login page", "token fb_dtsg")
    ):
        return Failure(
            "Sign-in required or session expired. Validate the account in Settings.",
            detail,
            True,
            revalidate=True,
        )
    if has(ig.QueryReturnedForbiddenException) or code(403):
        return Failure(
            "HTTP 403 • Access denied or media link expired. Check access, then retry.", detail, True
        )
    if has(ig.QueryReturnedNotFoundException) or code(404):
        return Failure(
            "HTTP 404 • Resource unavailable. Check the link and account permissions.", detail
        )
    if has(ig.BadCredentialsException):
        return Failure("Sign-in rejected. Check your username and password.", detail, True)
    if has(ig.ProfileNotExistsException):
        return Failure(
            "Profile unavailable. Instagram did not return profile data. Check visibility and session.",
            detail,
        )
    if (
        "did not contain the token" in raw
        or has(ig.QueryReturnedBadRequestException, KeyError, AttributeError)
        or "graphql" in raw
        and "error" in raw
    ):
        return Failure(
            "Possible Instagram API change. Check your session and Instaloader version.", detail
        )
    if has(ig.BadResponseException, json.JSONDecodeError, TypeError, IndexError) or "decode" in raw:
        return Failure("Incomplete or invalid Instagram response. Try again later.", detail)
    if has(ig.LoginException, ig.AbortDownloadException):
        return Failure("Instagram stopped the request. Check your account in Instagram.", detail, True)
    if has(ig.ConnectionException, requests.RequestException, TimeoutError):
        return Failure("Network or server failure. Check your connection and retry.", detail)
    if has(OSError):
        return Failure(
            "File operation failed. Check the drive, permissions and available space.", detail
        )
    return Failure(phase + " failed for an unknown reason. Check the target and retry.", detail)


class Blob(ct.Structure):
    _fields_ = [("length", ct.c_uint32), ("ptr", ct.c_void_p)]


def protect(data, decrypt=False):
    buf = ct.create_string_buffer(data)
    source, result = Blob(len(data), ct.addressof(buf)), Blob()
    api = ct.windll.crypt32
    fn = api.CryptUnprotectData if decrypt else api.CryptProtectData
    if not fn(ct.byref(source), None, None, None, None, 1, ct.byref(result)):
        raise ct.WinError()
    try:
        return ct.string_at(result.ptr, result.length)
    finally:
        ct.windll.kernel32.LocalFree(ct.c_void_p(result.ptr))


class Cookies(pickle.Unpickler):
    def find_class(self, module, name):
        raise pickle.UnpicklingError("Only plain cookie dictionaries are supported")


class Sessions:
    def __init__(self, home, external):
        self.home, self.external = home / "Accounts", external
        self.home.mkdir(exist_ok=True)

    def available(self):
        paths = {}
        for directory, pattern in [(self.external, "session-*"), (self.home, "*.dpapi")]:
            for path in directory.glob(pattern):
                try:
                    name = username(path.name[8:] if directory == self.external else path.stem)
                    if path.is_file() and not path.is_symlink():
                        paths[name] = path
                except ValueError:
                    continue
        return paths

    def load(self, loader, name):
        try:
            path = self.available()[username(name)]
            if path.stat().st_size > 1048576:
                raise ValueError
            if path.parent == self.home:
                data = json.loads(protect(path.read_bytes(), True))
            else:
                with path.open("rb") as f:
                    data = Cookies(f).load()
            if not isinstance(data, dict) or not all(
                isinstance(k, str) and isinstance(v, str) for k, v in data.items()
            ):
                raise ValueError
            loader.load_session(name, data)
        except Exception:
            raise Failure(
                "Session missing or unreadable. Sign in again.", "Local session", True
            ) from None

    def save(self, loader, name):
        path = self.home / (username(name) + ".dpapi")
        temp = path.with_suffix(".tmp")
        temp.write_bytes(protect(json.dumps(loader.save_session()).encode()))
        os.replace(temp, path)

    def forget(self, name):
        (self.home / (username(name) + ".dpapi")).unlink(missing_ok=True)


class Controller(ig.RateController):
    """Retain Instaloader's native windows between jobs, even across account changes."""

    def sleep(self, secs):
        end = time.monotonic() + secs
        while time.monotonic() < end:
            self.check()
            time.sleep(min(0.25, max(0, end - time.monotonic())))

    def wait_before_query(self, query_type):
        self.check()
        super().wait_before_query(query_type)


class Client:
    def __init__(self, sessions):
        self.sessions, self.controller, self.pending = sessions, None, None

    def create(self, check=lambda: None):
        def factory(context):
            if self.controller is None:
                self.controller = Controller(context)
            self.controller._context = context
            self.controller.check = check
            return self.controller

        loader = ig.Instaloader(
            quiet=True,
            rate_controller=factory,
            max_connection_attempts=1,
            request_timeout=25,
            fatal_status_codes=[401, 403, 429],
            iphone_support=False,
        )
        ctx = loader.context
        ctx.issue = None

        def warning(msg, *args, **kwargs):
            ctx.issue = diagnose(ig.ConnectionException(msg), "Instagram request")
            if ctx.issue.hold:
                raise ctx.issue

        ctx.error = warning
        # _from_page swallows 404s and maps absent embedded query data to "does not exist".
        original = ctx.get_page_data

        def page(path):
            try:
                data = original(path)
            except ig.QueryReturnedNotFoundException as exc:
                issue = diagnose(exc)
                if path.count("/") == 1 and path.endswith("/") and not issue.hold:
                    raise MissingPublicIdentity(str(issue), issue.detail) from None
                raise issue from None
            if path.count("/") == 1 and path.endswith("/"):
                if not any("xig_user_by_username" in item for item in data):
                    raise MissingPublicIdentity(
                        "Profile lookup returned incomplete data. Check session or API compatibility.",
                        "Profile page • missing embedded username query",
                    )
                if not any((item.get("xig_user_by_username") or {}).get("pk") for item in data):
                    raise MissingPublicIdentity(
                        "Profile unavailable to this page. Check spelling and account visibility.",
                        "Profile page • missing user ID. Existence cannot be determined.",
                    )
            return data

        ctx.get_page_data = page
        return loader

    def validate(self, loader, name):
        actual = loader.test_login()
        if loader.context.issue:
            raise loader.context.issue
        if not actual or actual.lower() != name:
            raise Failure(
                "Session expired or unverifiable. Sign in again or check API compatibility.",
                "Session validation • no matching identity",
                True,
                revalidate=True,
            )
        return name

    def connect(self, name, check=lambda: None):
        loader = self.create(check)
        if name:
            self.sessions.load(loader, name)
            self.validate(loader, name)
        return loader

    def login(self, name, secret, second=False):
        name = username(name)
        if second:
            loader, self.pending = self.pending, None
            loader.two_factor_login(secret)
        else:
            loader = self.create()
            try:
                loader.login(name, secret)
            except ig.TwoFactorAuthRequiredException:
                self.pending = loader
                return None
        self.validate(loader, name)
        self.sessions.save(loader, name)
        return name


def _page_profile_id(html):
    """Read only the profile page's own ID, never a viewer, post, or suggested user ID."""
    decoder = json.JSONDecoder()
    candidates = set()
    for key in re.finditer(r'"page_logging"\s*:\s*', html):
        try:
            entry, _ = decoder.raw_decode(html, key.end())
        except (ValueError, RecursionError):
            continue
        if not isinstance(entry, dict) or entry.get("name") != "profilePage":
            continue
        params = entry.get("params")
        if isinstance(params, dict):
            value = str(params.get("profile_id", ""))
            if re.fullmatch(r"[1-9][0-9]{0,19}", value):
                candidates.add(int(value))
    if len(candidates) != 1:
        raise Failure(
            "The signed-in page did not identify one profile. Check whether this account can open the profile in Instagram.",
            "Signed-in profile page • conflicting IDs"
            if candidates
            else "Signed-in profile page • missing ID",
        )
    return candidates.pop()


def _lookup_profile(ctx, name):
    # Instaloader #2770 / PR #2805. 4.16.2 always uses an anonymous page first.
    try:
        return ig.Profile.from_username(ctx, name)
    except (MissingPublicIdentity, ig.ProfileNotExistsException):
        if not ctx.is_logged_in:
            raise

    # Keep the native page loader's rate control, redirects and error handling.
    # Leaving the except block first keeps public 404s out of later diagnostics.
    html = ctx._get_page(ctx._session, username(name) + "/")
    profile_id = _page_profile_id(html)
    try:
        profile = ig.Profile.from_id(ctx, profile_id)
    except ig.ProfileNotExistsException:
        raise Failure(
            "Instagram did not return this profile to your signed-in account. Check access in Instagram.",
            "Signed-in profile metadata • missing user",
        ) from None
    # from_id already fetched and normalized the full authenticated query in this fork.
    # Do not repeat that query for every missing optional preview field.
    profile._has_full_metadata = True
    if profile.username != name or profile.userid != profile_id:
        raise Failure(
            "Profile identity mismatch. No files were requested.",
            "Signed-in metadata • username or ID did not match",
        )
    return profile


def resolve(loader, kind, value):
    if kind == "profile":
        profile = _lookup_profile(loader.context, value)
        post = None
    else:
        post = ig.Post.from_shortcode(loader.context, value)
        profile = post.owner_profile
    if kind == "profile" and profile.username.lower() != value:
        raise Failure(
            "Profile identity mismatch. Check the username and try again.", "Unexpected profile username"
        )
    return profile, post


def preview(loader, target):
    profile, _ = resolve(loader, *target)
    result = {}
    for key in (
        "username",
        "full_name",
        "biography",
        "followers",
        "followees",
        "mediacount",
        "is_verified",
        "is_private",
        "profile_pic_url_no_iphone",
    ):
        try:
            result[key] = getattr(profile, key)
        except KeyError:
            result[key] = None
    url = result.pop("profile_pic_url_no_iphone")
    if url:
        try:
            with loader.context.get_raw(url) as resp:
                result["image"] = resp.content
        except Exception as exc:
            failure = diagnose(exc)
            if failure.hold:
                raise failure
    return result
