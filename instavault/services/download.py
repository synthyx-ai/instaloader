"""Streaming archive engine. Does not import Qt or invoke the CLI."""

import heapq
import json
import os
import tempfile
import time
from itertools import islice
from pathlib import Path
from urllib.parse import urlsplit

import instaloader as ig

from ..database import checksum
from ..models import MEDIA, parse, safe, utc
from .accounts import Failure, diagnose, resolve


class Stop(Exception):
    pass


def recent(posts, after=0, before=0, check=lambda: None):
    """A three-place reorder buffer tolerates up to three older posts pinned first."""
    buffer = []
    for i, post in enumerate(posts):
        check()
        heapq.heappush(buffer, (-utc(post.date_utc), i, post))
        if len(buffer) > 3:
            negative, _, candidate = heapq.heappop(buffer)
            if -negative < after:
                return
            if not before or -negative < before:
                yield candidate
    while buffer:
        negative, _, candidate = heapq.heappop(buffer)
        if after <= -negative and (not before or -negative < before):
            yield candidate


def timeline(streams, count):
    """Merge feed and reel tabs, counting each post once before applying file filters."""
    seen = set()
    for post, source in heapq.merge(*streams, key=lambda pair: -utc(pair[0].date_utc)):
        if post.mediaid in seen:
            continue
        seen.add(post.mediaid)
        yield post, source
        if count and len(seen) >= count:
            break


def is_reel(post):
    node = getattr(post, "_node", {})
    data = node.get("iphone_struct") or node
    return data.get("product_type") == "clips" or bool(data.get("clips_metadata"))


def assets(post, source, selected):
    carousel = post.typename == "GraphSidecar"
    special = source in ("Stories", "Highlights", "Tagged")
    if carousel and not special and "Carousel media" not in selected:
        return
    nodes = post.get_sidecar_nodes() if carousel else [post]
    found = False
    for index, item in enumerate(nodes, 1):
        found = True
        video = item.is_video
        category = "Reels" if source == "Reels" else "Videos" if video else "Photos"
        folder = source if special else category
        pos = index if carousel else 0
        if (
            special
            or category in selected
            or (carousel and not {"Photos", "Videos"}.intersection(selected))
        ):
            if video:
                yield pos, folder, "Video", item.video_url, ".mp4"
            else:
                yield pos, folder, "Photo", item.display_url if carousel else item.url, ".jpg"
        if video and "Video thumbnails" in selected:
            yield pos, folder, "Thumbnail", item.display_url if carousel else item.url, "_cover.jpg"
    if not found:
        raise ig.BadResponseException()


def check_payload(header, kind):
    if kind == "Video":
        valid = header[4:8] in (b"ftyp", b"moov", b"styp", b"mdat")
    else:
        valid = header.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")) or header[8:12] == b"WEBP"
    if not valid:
        raise Failure("Invalid media response. No file saved.", "Content signature mismatch")


def unique(path):
    candidate, i = path, 1
    while candidate.exists():
        i += 1
        candidate = path.with_name(f"{path.stem} ({i}){path.suffix}")
    return candidate


class Download:
    def __init__(self, store, job, plan, check, progress=lambda *args: None):
        self.store, self.job, self.plan, self.check, self.progress = store, job, plan, check, progress
        self.stats = {"posts": 0, "saved": 0, "skipped": 0, "failed": 0, "media": 0}
        self.bytes = 0
        self.errors = []
        self.sources = set()
        self.retryable = True
        self.source = ""
        self.hashes = store.get("defaults", {}).get("hashes", False)
        self.verbose = store.get("defaults", {}).get("verbose", False)

    def log(self, line):
        self.store.log(self.job, line)

    def update(self, **fields):
        self.store.update(self.job, **self.stats, **fields)

    def fail(self, exc):
        failure = diagnose(exc, "Download")
        if failure.hold:
            raise failure
        if self.source in ("Feed", "Reels", "Tagged"):
            self.store.run(
                "INSERT OR REPLACE INTO retries VALUES(?,?,?)", self.job, self.code, self.source
            )
        else:
            self.retryable = False
        self.stats["failed"] += 1
        self.errors.append(failure)
        self.log(f"{self.code} • {failure}")
        self.update(message=str(failure), detail=failure.detail)

    def transfer(self, stream, url, kind):
        if not url:
            raise ig.BadResponseException()
        with self.loader.context.get_raw(url) as response:
            response.raise_for_status()
            length = int(response.headers.get("Content-Length", 0))
            first = True
            for chunk in response.iter_content(128 * 1024):
                self.check()
                if not chunk:
                    continue
                if first:
                    check_payload(chunk, kind)
                    first = False
                stream.write(chunk)
                self.bytes += len(chunk)
                self.progress(self.bytes, self.stats["posts"])
            if first or (
                length and not response.headers.get("Content-Encoding") and stream.tell() != length
            ):
                raise Failure("Incomplete transfer. Retry to download again.", "Media length mismatch")

    def save(self, pos, folder, kind, data, ext):
        self.check()
        identity = f"{self.pid}:{self.mid}:{pos}:{kind}"
        if self.plan.duplicate == "Skip existing" and self.store.existing(identity, self.check):
            self.stats["skipped"] += 1
            if self.verbose:
                self.log(f"Skipped {self.code} • {kind} {pos}")
            self.update()
            return
        path = self.plan.path(self.name, folder, self.stamp, self.code, self.mid, pos, ext)
        path.parent.mkdir(parents=True, exist_ok=True)
        path = unique(path)
        self.update(current=path.name)
        temp = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=path.parent, suffix=".part", prefix=".iv-", delete=False
            ) as f:
                temp = Path(f.name)
                if callable(data):
                    value = data()
                    if kind != "Caption":
                        value = json.dumps(value, ensure_ascii=False, indent=2, default=str)
                    f.write(value.encode("utf-8"))
                else:
                    self.transfer(f, data, kind)
                f.flush()
                os.fsync(f.fileno())
            self.check()
            # Windows rename refuses to overwrite a destination created during the transfer.
            digest = checksum(temp, self.check) if self.hashes else None
            temp.rename(path)
            self.store.index(
                identity,
                self.mid,
                self.code,
                self.name,
                self.pid,
                pos,
                self.stamp,
                path,
                kind,
                folder,
                digest,
            )
        finally:
            if temp:
                temp.unlink(missing_ok=True)
        self.stats["saved"] += 1
        if kind in ("Photo", "Video", "Thumbnail"):
            self.stats["media"] += 1
        self.log("Saved " + path.name)
        self.update()

    def comments(self, post):
        def record(c):
            return {
                "id": c.id,
                "author": c.owner.username,
                "text": c.text,
                "published": c.created_at_utc.isoformat() + "Z",
            }

        result = []
        for c in post.get_comments():
            self.check()
            result.append(dict(**record(c), replies=[record(r) for r in c.answers]))
        return result

    def item(self, post, source):
        self.check()
        self.source = source
        self.mid, self.code, self.stamp = post.mediaid, post.shortcode, utc(post.date_utc)
        self.stats["posts"] += 1
        self.update(current=self.code)
        selected = self.plan.selection
        try:
            for asset in assets(post, source, selected):
                try:
                    self.save(*asset)
                except Stop:
                    raise
                except Exception as exc:
                    self.fail(exc)
            if "Captions" in selected and post.caption:
                self.save(0, "Metadata", "Caption", lambda: post.caption, ".txt")
            if "JSON metadata" in selected:
                self.save(0, "Metadata", "JSON", lambda: ig.get_json_structure(post), ".json")
            if "Comments" in selected and source not in ("Stories", "Highlights"):
                self.save(0, "Metadata", "Comments", lambda: self.comments(post), "_comments.json")
        except Stop:
            raise
        except Exception as exc:
            self.fail(exc)

    def cutoff(self, source):
        self.sources.add(source)
        if self.plan.incremental:
            mark = self.store.one(
                "SELECT stamp FROM marks WHERE profile=? AND source=?", self.pid, source
            )
            if mark:
                return mark[0]
        return self.plan.after

    def stream(self, posts, source):
        for post in recent(posts, self.cutoff(source), self.plan.before, self.check):
            yield post, "Reels" if source == "Feed" and is_reel(post) else source

    def reel_stream(self, profile):
        # A reels-tab schema change should not prevent saving accessible feed posts.
        try:
            yield from self.stream(profile.get_reels(), "Reels")
        except Stop:
            raise
        except Exception as exc:
            failure = diagnose(exc, "Reels tab")
            if failure.hold:
                raise Failure(
                    "Reels tab stopped. " + str(failure),
                    failure.detail,
                    True,
                    revalidate=failure.revalidate,
                ) from None
            if isinstance(exc, ig.PrivateProfileNotFollowedException):
                raise failure
            self.source = ""
            self.code = "Reels tab"
            self.fail(failure)

    def archive(self, profile):
        p = self.plan
        selected = set(p.selection)
        if "Profile picture" in selected:
            url = profile.profile_pic_url_no_iphone
            if not url:
                raise ig.BadResponseException()
            self.mid = "avatar-" + Path(urlsplit(url).path).stem
            self.code, self.stamp = "profile", self.started
            self.save(0, "Photos", "Photo", url, ".jpg")
        streams = []
        separate_reels = "Reels" in selected and p.reels_tab and bool(p.account)
        if (
            selected.intersection(("Photos", "Videos", "Carousel media", "Video thumbnails"))
            or (not selected.difference(MEDIA[8:]))
            or ("Reels" in selected and not separate_reels)
        ):
            self.log("Reading profile feed")
            streams.append(self.stream(profile.get_posts(), "Feed"))
        if separate_reels:
            self.log("Reading separate Reels tab")
            streams.insert(0, self.reel_stream(profile))
        elif "Reels" in selected:
            self.log("Including reels visible in the profile feed only.")
        for post, source in timeline(streams, p.limit):
            self.item(post, source)
        if (
            streams
            and not self.stats["posts"]
            and not self.errors
            and not (p.incremental or p.before or p.after)
        ):
            if profile.is_private and profile.username != p.account:
                raise Failure(
                    "Private profile returned no posts. Check approved access.", "Timeline empty"
                )
            if "Feed" in self.sources and profile.mediacount:
                raise Failure("Timeline unexpectedly empty. Check account access or API compatibility.")
        if "Tagged posts" in selected:
            for post, source in islice(
                self.stream(profile.get_tagged_posts(), "Tagged"), p.limit or None
            ):
                self.item(post, source)
        for source in ("Stories", "Highlights"):
            if source in selected:
                cutoff = self.cutoff(source)
                groups = (
                    self.loader.get_stories([profile.userid])
                    if source == "Stories"
                    else self.loader.get_highlights(profile)
                )
                for group in groups:
                    for item in group.get_items():
                        self.check()
                        stamp = utc(item.date_utc)
                        if cutoff <= stamp and (not p.before or stamp < p.before):
                            self.item(item, source)

    def run(self, loader):
        self.loader, self.started = loader, time.time()
        self.check()
        kind, value = parse(self.plan.target)
        self.log("Resolving " + value)
        try:
            profile, post = resolve(loader, kind, value)
        except Stop:
            raise
        except Exception as exc:
            raise diagnose(exc, "Profile lookup" if kind == "profile" else "Post lookup") from None
        self.name, self.pid = profile.username, str(profile.userid)
        folder = Path(self.plan.root) / safe(self.name)
        self.update(profile=self.name, folder=str(folder), current="Reading archive…")
        if self.plan.retry_posts:
            for code, source in self.plan.retry_posts:
                self.check()
                self.code, self.source = code, source
                try:
                    retry = ig.Post.from_shortcode(self.loader.context, code)
                except Stop:
                    raise
                except Exception as exc:
                    self.fail(exc)
                    continue
                self.item(retry, source)
        elif post is None:
            self.archive(profile)
        else:
            self.item(post, "Reels" if kind == "reel" or is_reel(post) else "Feed")
        self.check()
        if self.errors:
            if not self.retryable:
                self.store.run("DELETE FROM retries WHERE job=?", self.job)
            raise self.errors[0]
        if not self.stats["saved"] and not self.stats["skipped"]:
            if self.stats["posts"]:
                return "No matching files"
            return "No new items" if self.plan.incremental else "No matching posts"
        if not self.plan.before and not self.plan.after:
            for source in self.sources:
                self.store.run(
                    "INSERT OR REPLACE INTO marks VALUES(?,?,?)", self.pid, source, int(self.started)
                )
        return "Completed" if self.stats["saved"] else "Up to date"
