"""Self-updater for Jarvis.

The bot checks its GitHub repository for a newer ``VERSION``.  If one exists
it asks in the logs / console whether to update.  Answering no remembers that
version as skipped; answering yes (or pressing Update in the control room)
downloads the branch archive, copies new files over the install while keeping
secrets and runtime data, then restarts the process.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

import aiohttp

from .version import __version__, version_file

log = logging.getLogger(__name__)

PROTECTED_NAMES = {
    ".env",
    "token.txt",
    "serverID.txt",
    "jarvis_usage.json",
    "jarvis_usage.json.tmp",
    "jarvis_runtime.json",
    "jarvis_runtime.json.tmp",
    "jarvis_update.json",
    "jarvis_update.json.tmp",
}
PROTECTED_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules", ".mypy_cache", ".pytest_cache"}
VERSION_RE = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:[-+](.*))?$", re.IGNORECASE)


def _strip_v(value: Any) -> str:
    return re.sub(r"^[vV]", "", str(value or "").strip())


def parse_version(value: Any) -> tuple[int, int, int, int] | None:
    """Return a comparable tuple, or None if the value is not a version."""
    text = str(value or "").strip()
    match = VERSION_RE.match(text)
    if not match:
        return None
    major, minor, patch = (int(match.group(i) or 0) for i in (1, 2, 3))
    # A pre-release sorts before the final release of the same version.
    suffix = match.group(4) or ""
    stage = 0 if suffix else 1
    return (major, minor, patch, stage)


def is_newer(candidate: Any, current: Any) -> bool:
    cand = parse_version(candidate)
    curr = parse_version(current)
    if cand is None or curr is None:
        return False
    return cand > curr


def _protected(relative: Path) -> bool:
    parts = relative.parts
    if not parts:
        return True
    if any(part in PROTECTED_DIRS for part in parts):
        return True
    name = parts[-1]
    if name in PROTECTED_NAMES:
        return True
    if name.startswith(".env.") and name != ".env.example":
        return True
    if name.endswith((".pyc", ".pyo", ".db", ".db-shm", ".db-wal", ".log", ".sqlite", ".sqlite3")):
        return True
    if name.startswith("jarvis_usage.json") or name.startswith("jarvis_runtime.json"):
        return True
    return False


class AutoUpdater:
    def __init__(self, bot):
        self.bot = bot
        self.settings = bot.settings
        self.runtime = bot.runtime
        self.base_dir = Path(getattr(self.settings, "base_dir", Path(__file__).resolve().parent.parent))
        self.repo = str(getattr(self.settings, "update_repo", "") or "0pl1v10n/Jarvis-for-discord").strip("/")
        self.branch = str(getattr(self.settings, "update_branch", "") or "main").strip("/")
        self._task: asyncio.Task | None = None
        self._check_lock = asyncio.Lock()
        self._apply_lock = asyncio.Lock()
        self._restarting = False
        self._prompting = False
        self._notified = ""

    # -- state -------------------------------------------------------------
    def current_version(self) -> str:
        return version_file(self.base_dir) or __version__

    def _env_auto_check(self) -> bool:
        return bool(getattr(self.settings, "update_check", True))

    def auto_check(self) -> bool:
        override = self.runtime.get("updates.auto_check")
        if isinstance(override, bool):
            return override
        return self._env_auto_check()

    def interval_seconds(self) -> float:
        hours = float(getattr(self.settings, "update_interval_hours", 6.0) or 6.0)
        return max(300.0, hours * 3600.0)

    def status(self) -> dict[str, Any]:
        current = self.current_version()
        updates = self.runtime.get("updates", {}) or {}
        latest = _strip_v(updates.get("latest_version"))
        available = bool(latest) and is_newer(latest, current)
        skipped = _strip_v(updates.get("skipped_version"))
        return {
            "current": current,
            "latest": latest or current,
            "available": available,
            "skipped": skipped,
            "skipped_current": bool(available and skipped == latest),
            "release_url": str(updates.get("latest_url") or f"https://github.com/{self.repo}"),
            "notes": str(updates.get("latest_notes") or ""),
            "published_at": str(updates.get("published_at") or ""),
            "checked_at": float(updates.get("checked_at") or 0.0),
            "last_error": str(updates.get("last_error") or ""),
            "auto_check": self.auto_check(),
            "interval_hours": round(self.interval_seconds() / 3600.0, 2),
            "repo": self.repo,
            "branch": self.branch,
            "busy": self._apply_lock.locked(),
            "restarting": self._restarting,
            "last_applied_version": _strip_v(updates.get("last_applied_version")),
            "last_applied_at": float(updates.get("last_applied_at") or 0.0),
            "apply_error": str(updates.get("last_apply_error") or ""),
        }

    def set_auto_check(self, enabled: bool) -> None:
        self.runtime.set("updates.auto_check", bool(enabled))
        log.info("Automatic update checks %s", "enabled" if enabled else "disabled")

    async def skip(self, version: str | None = None) -> dict[str, Any]:
        target = _strip_v(version or self.status().get("latest") or "")
        if not target:
            return self.status()
        self.runtime.set("updates.skipped_version", target)
        log.info("Update to v%s skipped; Jarvis will not prompt again for this version.", target)
        return self.status()

    # -- checking ----------------------------------------------------------
    async def _get(self, session: aiohttp.ClientSession, url: str, *, api: bool = False) -> tuple[int, str]:
        headers = {"User-Agent": "Jarvis-Updater (Discord bot)"}
        if api:
            headers["Accept"] = "application/vnd.github+json"
        timeout = aiohttp.ClientTimeout(total=20)
        async with session.get(url, headers=headers, timeout=timeout) as response:
            text = await response.text()
            return response.status, text

    async def _fetch_remote(self) -> dict[str, Any]:
        raw_url = f"https://raw.githubusercontent.com/{self.repo}/{self.branch}/VERSION?t={int(time.time())}"
        release_url = f"https://api.github.com/repos/{self.repo}/releases/latest"
        own_session = getattr(self.bot, "session", None) is None
        session = getattr(self.bot, "session", None) or aiohttp.ClientSession()
        try:
            raw_result, release_result = await asyncio.gather(
                self._get(session, raw_url),
                self._get(session, release_url, api=True),
                return_exceptions=True,
            )
        finally:
            if own_session:
                await session.close()

        candidates: list[tuple[str, str]] = []  # (version, source)
        errors: list[str] = []

        if isinstance(raw_result, Exception):
            errors.append(f"branch VERSION: {raw_result}")
        else:
            status, text = raw_result
            if status == 200 and parse_version(text.strip().splitlines()[0] if text.strip() else ""):
                candidates.append((_strip_v(text.strip().splitlines()[0]), "branch"))

        release: dict[str, Any] = {}
        if isinstance(release_result, Exception):
            errors.append(f"latest release: {release_result}")
        else:
            status, text = release_result
            if status == 200:
                try:
                    release = json.loads(text)
                except json.JSONDecodeError:
                    release = {}
                tag = str(release.get("tag_name") or "").strip()
                if parse_version(tag):
                    candidates.append((_strip_v(tag), "release"))
            elif status != 404:
                errors.append(f"latest release: HTTP {status}")

        if not candidates:
            raise RuntimeError("; ".join(errors) or "No version information found on GitHub.")

        # Prefer the highest version; tie-break toward release metadata.
        candidates.sort(key=lambda item: parse_version(item[0]) or (0, 0, 0, 0), reverse=True)
        version = _strip_v(candidates[0][0])
        parsed_release = parse_version(release.get("tag_name")) if release else None
        if parsed_release is not None and parsed_release == parse_version(version):
            return {
                "version": version,
                "url": str(release.get("html_url") or f"https://github.com/{self.repo}/releases"),
                "notes": str(release.get("body") or "")[:4000],
                "published_at": str(release.get("published_at") or ""),
            }
        return {
            "version": version,
            "url": f"https://github.com/{self.repo}/tree/{self.branch}",
            "notes": f"New version published on the {self.branch} branch.",
            "published_at": "",
        }

    async def check(self, *, force: bool = False) -> dict[str, Any]:
        async with self._check_lock:
            now = time.time()
            current_state = self.runtime.get("updates", {}) or {}
            if not force and now - float(current_state.get("checked_at") or 0) < 20:
                return self.status()
            try:
                remote = await self._fetch_remote()
            except Exception as exc:
                message = str(exc) or type(exc).__name__
                self.runtime.update_section(
                    "updates",
                    {"checked_at": now, "last_error": message[:500]},
                )
                log.warning("Update check failed: %s", message)
                return self.status()
            self.runtime.update_section(
                "updates",
                {
                    "latest_version": remote["version"],
                    "latest_url": remote["url"],
                    "latest_notes": remote.get("notes", ""),
                    "published_at": remote.get("published_at", ""),
                    "checked_at": now,
                    "last_error": "",
                },
            )
            status = self.status()
            if status["available"]:
                log.info(
                    "Update check: Jarvis v%s -> v%s is available",
                    status["current"],
                    status["latest"],
                )
            else:
                log.info("Update check: Jarvis v%s is up to date", status["current"])
            return status

    # -- applying ----------------------------------------------------------
    def _extract_archive(self, archive: Path) -> dict[str, Any]:
        base = self.base_dir.resolve()
        written = 0
        kept = 0
        with zipfile.ZipFile(archive) as zf:
            names = zf.namelist()
            root_prefix = ""
            if names:
                first = names[0].split("/")[0]
                if first and any(name.startswith(first + "/jarvis/") for name in names):
                    root_prefix = first + "/"
            if not root_prefix:
                raise RuntimeError("Update archive does not contain a Jarvis source tree.")
            if not any(name == root_prefix + "run.py" for name in names):
                raise RuntimeError("Update archive is missing run.py.")
            for info in zf.infolist():
                if info.is_dir():
                    continue
                raw_name = info.filename
                if not raw_name.startswith(root_prefix):
                    continue
                relative = Path(raw_name[len(root_prefix):])
                if not relative.parts or raw_name.startswith("/") or ".." in relative.parts:
                    continue
                if relative.parts[0] == "__MACOSX":
                    continue
                if _protected(relative):
                    kept += 1
                    continue
                destination = (base / relative).resolve()
                if base not in destination.parents and destination != base:
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as source, open(destination, "wb") as target:
                    shutil.copyfileobj(source, target)
                written += 1
        return {"files": written, "preserved": kept}

    def _apply_failed(self, message: str) -> dict[str, Any]:
        self.runtime.set("updates.last_apply_error", message[:500])
        return {"ok": False, "error": message}

    async def apply_update(self) -> dict[str, Any]:
        async with self._apply_lock:
            self.runtime.set("updates.last_apply_error", "")
            status = await self.check(force=True)
            if not status.get("available"):
                return self._apply_failed(status.get("last_error") or "Jarvis is already up to date.")
            previous = status["current"]
            latest = status["latest"]
            url = f"https://github.com/{self.repo}/archive/refs/heads/{self.branch}.zip"
            own_session = getattr(self.bot, "session", None) is None
            session = getattr(self.bot, "session", None) or aiohttp.ClientSession()
            temp_dir = Path(tempfile.mkdtemp(prefix="jarvis_update_"))
            archive = temp_dir / "update.zip"
            try:
                log.info("Downloading Jarvis v%s from %s...", latest, url)
                timeout = aiohttp.ClientTimeout(total=120)
                async with session.get(
                    url, headers={"User-Agent": "Jarvis-Updater (Discord bot)"}, timeout=timeout
                ) as response:
                    if response.status != 200:
                        return self._apply_failed(f"Download failed with HTTP {response.status}.")
                    with open(archive, "wb") as handle:
                        async for chunk in response.content.iter_chunked(64 * 1024):
                            handle.write(chunk)
                if archive.stat().st_size > 50 * 1024 * 1024:
                    return self._apply_failed("Update archive is unexpectedly large; refusing to apply it.")
                stats = await asyncio.to_thread(self._extract_archive, archive)
            except Exception as exc:
                log.exception("Could not download or apply the update")
                return self._apply_failed(str(exc) or type(exc).__name__)
            finally:
                if own_session:
                    await session.close()
                shutil.rmtree(temp_dir, ignore_errors=True)

            self.runtime.update_section(
                "updates",
                {
                    "skipped_version": "",
                    "last_applied_version": latest,
                    "last_applied_at": time.time(),
                    "last_apply_error": "",
                },
            )
            log.info(
                "Jarvis updated from v%s to v%s (%d files updated, %d local files preserved).",
                previous,
                latest,
                stats["files"],
                stats["preserved"],
            )
            return {"ok": True, "from": previous, "to": latest, **stats}

    async def apply_and_restart(self) -> None:
        result = await self.apply_update()
        if result.get("ok"):
            log.info("Update installed; restarting Jarvis to run v%s...", result.get("to"))
            await self.restart(delay=1.0)
        else:
            log.error("Update failed: %s", result.get("error"))

    async def restart(self, delay: float = 1.0) -> None:
        if self._restarting:
            return
        self._restarting = True
        if delay > 0:
            await asyncio.sleep(delay)
        if os.getenv("JARVIS_NO_RESTART") == "1":
            log.info("JARVIS_NO_RESTART is set; update applied without restarting the process.")
            self._restarting = False
            return
        log.info("Restarting Jarvis now...")
        try:
            await self.bot.close()
        except Exception:
            log.exception("Clean shutdown before restart failed")
        run_py = self.base_dir / "run.py"
        args = [sys.executable, str(run_py), *sys.argv[1:]] if run_py.exists() else [sys.executable, *sys.argv]
        try:
            os.chdir(self.base_dir)
            os.execv(sys.executable, args)
        except Exception:
            log.exception("Automatic restart failed; start Jarvis again manually.")
            self._restarting = False

    # -- background loop ---------------------------------------------------
    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="jarvis-updater")

    async def stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        self._task = None

    async def _loop(self) -> None:
        await asyncio.sleep(8)
        while True:
            try:
                if self.auto_check():
                    await self.check()
                    status = self.status()
                    if status["available"] and not status["skipped_current"]:
                        await self._handle_available(status)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Automatic update check failed")
            await asyncio.sleep(self.interval_seconds())

    async def _handle_available(self, status: dict[str, Any]) -> None:
        latest = status["latest"]
        current = status["current"]
        interactive = False
        try:
            interactive = bool(sys.stdin and sys.stdin.isatty())
        except Exception:
            interactive = False
        if interactive and not self._prompting:
            self._prompting = True
            self._notified = latest
            log.warning(
                "Update available: Jarvis v%s -> v%s. Should Jarvis update to the latest version?",
                current,
                latest,
            )
            try:
                answer = await asyncio.to_thread(input, "Update Jarvis now? [y/N]: ")
            except (EOFError, OSError, KeyboardInterrupt):
                answer = ""
            finally:
                self._prompting = False
            if str(answer).strip().lower() in {"y", "yes"}:
                log.info("Update accepted; installing Jarvis v%s...", latest)
                await self.apply_and_restart()
            else:
                await self.skip(latest)
            return
        if self._notified != latest:
            self._notified = latest
            log.warning(
                "Update available: Jarvis v%s -> v%s. Should Jarvis update to the latest version? "
                "Open the web control room -> Updates to apply it (console is not interactive).",
                current,
                latest,
            )
