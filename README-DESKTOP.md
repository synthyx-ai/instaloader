# Synthyx InstaVault for Windows

A local PySide6 desktop front end for the Instaloader 4.16.2 checkout. The application imports the package alongside desktop.py. The original package, CLI and its sessions remain independent.

## Run

Open PowerShell in the checkout. Use 64-bit Python 3.10 with the Windows Python launcher.

```powershell
Set-Location 'X:\insta\instaloader'
.\setup.ps1
.\run.ps1
```

Use `./setup.ps1 -Shortcut` to create an optional desktop shortcut for the source installation. If local scripts are disabled, run each using `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1` or the corresponding script name. This applies only to that process.

```powershell
.\.venv-desktop\Scripts\python.exe -m unittest discover -s instavault/tests -v
.\build.ps1
& '.\dist\Synthyx InstaVault\Synthyx InstaVault.exe'
```

The build replaces the generated distribution. Close the app before rebuilding. Distribute the **entire** dist\Synthyx InstaVault directory with its _internal folder. The bundle contains Python and Qt. It is unsigned. Preserve the included Instaloader license and review the redistribution terms of bundled libraries before external distribution.

## First archive

1. In Settings choose a local account and select **Use & validate**, or sign in and enter a two-factor code when prompted. A sole session is preselected but remains unverified until used. Guest mode supports only publicly available responses.
2. In New Download enter a username or direct profile, post or reel link. Fetch profile is optional. Choose the scope and destination. **Start download** queues the request immediately. **Add paused** lets you start it later.
3. Watch Download Queue. The log distinguishes files saved, media files, duplicates, and failures. Select a failed job and expand Error details. Open the folder or browse Media Library. Dashboard totals and the library cover files indexed by this app. Existing CLI downloads are left untouched.
4. Save an account from the profile preview or Saved Profiles. Select multiple rows with Ctrl or Shift and choose Update selected to request new publications with the current defaults. Removing a saved profile keeps its files.

## Scope and file handling

- Post limits count distinct posts before filtering file types. By default, Reels includes clips found on the profile feed. Enable **Also scan the separate Reels tab** to request the additional tab while signed in. When enabled, the feed and reels tab are merged by publication date. A Reels-only job with this option uses just the separate tab. Earlier jobs without the new setting use the feed on retry. Guest mode sees only reels exposed on the feed. Reel classification depends on the product type returned by Instagram. The fork may request extra metadata per reel. Tagged posts have a separate limit. Stories and highlights are separate collections filtered by date, with no post cap. The profile picture is a current snapshot. Direct links process one post.
- The deprecated pinned flag is unreliable. A three-post reorder buffer tolerates up to three old posts pinned to the front of each otherwise newest-first stream. Dates in filters and filenames are UTC. Both selected calendar dates are inclusive. A nonchronological response outside that window can affect selection.
- Photo and video switches filter normal posts and enabled carousel children. Carousel alone selects both kinds of children. Tagged posts, highlights and stories include both formats independently. Captions, comments, JSON, and covers are separate outputs when available. Media only resets to photos, videos, reels and carousels.
- Each profile gets its own folder. Type and year/month folders are optional and created as needed. Filename fields are shown in the form. Position is one-based for carousel children and zero otherwise. Name conflicts get a numeric suffix. Existing files are never replaced. Duplicate checks use profile ID, media ID, position and output type across all destinations. Select Keep another copy for a separate copy.
- Pausing or cancelling stops at a transfer, iteration or rate-wait checkpoint. An in-flight request may need to time out first. Resume re-evaluates the original scope. Retry failed uses individual shortcodes for failed feed, reel and tagged posts when available. For lookup, collection or story failures it re-evaluates the job. Both skip files already indexed and intact. A changing feed can move an item outside a limited window. Use its direct link if needed. Counts on resume reflect the new pass. An abrupt process exit can leave an unindexed .iv-*.part file. Active jobs reopen paused. Clear completed removes rows from the queue view only.
- Settings → Verify files & optimize checks indexed file lengths and database integrity. Re-run the original scope to recover missing media. A disconnected drive can appear missing until checked again. Enable SHA-256 verification to detect same-size changes on subsequent checks. Verify files computes baseline hashes for earlier downloads when enabled. The library displays 120 items per page. Double-click or press Enter to preview. Use arrows, Space, F and Delete for navigation, playback or slideshow, favorites and confirmed permanent deletion. Playback depends on Qt multimedia codec support.

## Automation and privacy

Schedules are opt-in per saved profile, use the account selected when saving, and run while the app is open or minimized. Daily and weekly mean 24 and 168 hours. Custom intervals start at one hour. Scheduled jobs are admitted at least 15 minutes apart. Jobs for a different account pause until you select that account. No automatic account switching. Manual and scheduled updates use a successful archive's start time by source. Date-limited and single-post jobs do not advance that time. The first incremental pass for a source can read its full history. Run a limited archive first to establish a baseline. New-only updates do not backfill earlier files, edits or newly added tags on old posts.

Session or challenge failures and rate limits suspend scheduling. Check your account in Instagram, allow any limits to clear, validate your login and select Resume scheduling in Settings. Review paused jobs separately. Instaloader's native rate controller remains in use. One network task runs at a time. Use only accounts and content you are authorized to access.

Instaloader 4.16.2 starts Profile.from_username with a logged-out page, even for a valid signed-in session. Profile._from_page converts both a 404 and missing embedded user ID into ProfileNotExistsException. Authenticated metadata can also lack a user object. When the public page omits the profile ID or returns 404, a signed-in user gets one additional lookup of the profile page using the same session. InstaVault accepts only a single unambiguous profile ID and verifies both the username and ID against authenticated metadata before using it. This addresses [upstream issue #2770](https://github.com/instaloader/instaloader/issues/2770) using the approach in [PR #2805](https://github.com/instaloader/instaloader/pull/2805). Guest lookups, login challenges, permission denials and rate limits do not trigger a signed-in retry. Neither an empty result nor a 404 proves account deletion. API changes, private access, login requirements, challenge flows, and server responses can prevent access. The app does not bypass them.

Data lives in %LOCALAPPDATA%\Synthyx\InstaVault. SQLite contains settings, targets, notes, paths, history and sanitized events. Thumbnails are cached locally. Clear them separately in Settings. Session discovery lists session-* in %LOCALAPPDATA%\Instaloader. Only use your own trusted sessions. App logins store cookies using Windows DPAPI for the current user. Logout clears the active app login and selection locally. It does not revoke a service session or delete the CLI session. Passwords are not persisted. Downloaded metadata and comments can contain personal information and media URLs. Protect your data directory and download folders accordingly. Start with Windows is off by default and uses the current user's Run key if enabled.

Tests use fake responses and temporary folders. No live Instagram service or local account is required.
