"""Shared job format. All publication times and calendar filters are UTC."""

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from string import Formatter
from urllib.parse import urlsplit

MEDIA = (
    "Photos",
    "Videos",
    "Reels",
    "Carousel media",
    "Stories",
    "Highlights",
    "Tagged posts",
    "Profile picture",
    "Captions",
    "Comments",
    "JSON metadata",
    "Video thumbnails",
)
LIMITS = [10, 25, 50, 100, 250, 500]
DEFAULT = {
    "root": r"X:\insta\downloads",
    "limit": 25,
    "selection": list(MEDIA[:4]),
    "folders": True,
    "months": False,
    "pattern": "{date}_{shortcode}_{position}",
    "duplicate": "Skip existing",
    "reels_tab": False,
    "theme": "Charcoal",
    "notify": True,
    "tray": False,
    "startup": False,
    "verbose": False,
    "hashes": False,
}
RESERVED = {
    "p",
    "reel",
    "reels",
    "stories",
    "accounts",
    "explore",
    "direct",
    "about",
    "tv",
    "legal",
    "developer",
    "challenge",
    "share",
}


def username(value):
    name = value.lower()
    if (
        not re.fullmatch(r"[a-z0-9_][a-z0-9_.]{0,29}", name)
        or ".." in name
        or name.endswith(".")
        or name in RESERVED
    ):
        raise ValueError("Invalid username. Use 1–30 letters, digits, underscores or internal periods.")
    return name


def parse(value):
    value = value.strip()
    if "/" not in value and ":" not in value:
        return "profile", username(value.removeprefix("@"))
    url = urlsplit(value if "://" in value else "https://" + value)
    if url.scheme not in ("http", "https") or url.netloc.lower() not in (
        "instagram.com",
        "www.instagram.com",
        "m.instagram.com",
    ):
        raise ValueError("Use an Instagram profile, post or reel link.")
    parts = url.path.strip("/").split("/")
    if len(parts) == 1:
        return "profile", username(parts[0])
    if len(parts) == 3:
        username(parts.pop(0))
    if (
        len(parts) == 2
        and parts[0] in ("reel", "reels", "p", "tv")
        and re.fullmatch(r"[\w-]{1,11}", parts[1], re.ASCII)
    ):
        return ("reel" if parts[0].startswith("reel") else "post"), parts[1]
    raise ValueError("Invalid link. Use a profile URL or a direct /p/ or /reel/ link.")


def utc(dt):
    return dt.replace(tzinfo=timezone.utc).timestamp()


def safe(value):
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(value))[:145].strip(" .")
    if not s or re.fullmatch(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", s, re.IGNORECASE):
        s = "_" + s
    return s


@dataclass
class Plan:
    target: str
    account: str = ""
    root: str = DEFAULT["root"]
    limit: int = 25  # zero means unlimited
    selection: list = field(default_factory=lambda: list(MEDIA[:4]))
    folders: bool = True
    months: bool = False
    pattern: str = DEFAULT["pattern"]
    duplicate: str = DEFAULT["duplicate"]
    reels_tab: bool = False
    after: float = 0
    before: float = 0
    incremental: bool = False
    scheduled: bool = False
    retry_posts: list = field(default_factory=list)

    def validate(self):
        parse(self.target)
        if self.account:
            username(self.account)
        if not self.selection or not set(self.selection) <= set(MEDIA):
            raise ValueError("Select at least one media or metadata option.")
        if not Path(self.root).is_absolute():
            raise ValueError("Choose an absolute destination folder.")
        if self.limit < 0 or (self.before and self.after >= self.before):
            raise ValueError("Check the post limit and date order.")
        if not self.pattern.strip() or re.search(r'[<>:"/\\|?*]', self.pattern):
            raise ValueError("Use a valid filename pattern without folder separators.")
        for _, key, fmt, conv in Formatter().parse(self.pattern):
            if (
                fmt
                or conv
                or (
                    key is not None
                    and key not in ("username", "date", "shortcode", "id", "position", "type")
                )
            ):
                raise ValueError("Unknown filename field. Check the allowed fields.")
        return self

    def path(self, name, folder, stamp, code, mid, pos, ext):
        dt = datetime.fromtimestamp(stamp, timezone.utc)
        directory = Path(self.root) / safe(username(name))
        if self.folders:
            directory /= folder
        if self.months:
            directory /= dt.strftime("%Y/%m")
        stem = self.pattern.format(
            username=name,
            date=dt.strftime("%Y-%m-%d_%H-%M-%S"),
            shortcode=code or mid,
            id=mid,
            position=pos,
            type=folder,
        )
        return directory / (safe(stem) + ext)


def size(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if n else "0 B"
        n /= 1024


def local(ts):
    return datetime.fromtimestamp(ts).strftime("%b %d, %Y  %H:%M") if ts else "—"
