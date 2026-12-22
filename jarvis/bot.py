"""Jarvis 3.5 Discord client."""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import os
import re
import time
from collections import deque
from typing import Any

import aiohttp
import discord

from . import triggers
from .actions import *  # noqa: F401,F403  (imports every action module)
from .ai.agent import JarvisAgent
from .ai.router import ModelRouter
from .ai.types import ImageInput
from .ai.usage import UsageTracker
from .ai.tools import Risk
from .confirmations import ApprovalManager, ConfirmationManager
from .context import ActionContext
from .database import Database
from .features import Features
from .memory import ConversationMemory
from .runtime import AI_FIELDS, RuntimeState, apply_runtime_settings, coerce_presence
from .updater import AutoUpdater
from .util import humanize_mentions, split_message, truncate, utcnow
from .actions.voice import MusicManager

log = logging.getLogger(__name__)

SLEEP_RE = re.compile(
    r"\b(?:go to sleep|stop responding|be quiet|stand down|sleep now|quiet mode|shut up)\b",
    re.IGNORECASE,
)
FORGET_RE = re.compile(
    r"\b(?:forget (?:this|the|our) conversation|clear (?:your )?memory|"
    r"start over|reset (?:the|this) conversation|forget everything)\b",
    re.IGNORECASE,
)


def _decode_image(value: Any, label: str) -> bytes:
    text = str(value or "").strip()
    match = re.match(
        r"^data:image/(?:png|jpe?g|gif|webp);base64,(.+)$",
        text,
        re.IGNORECASE | re.DOTALL,
    )
    if not match:
        raise ValueError(f"{label} must be a PNG, JPEG, GIF, or WebP image.")
    try:
        raw = base64.b64decode(match.group(1), validate=True)
    except (binascii.Error, ValueError):
        raise ValueError(f"{label} image data is not valid base64.") from None
    if not raw:
        raise ValueError(f"{label} image is empty.")
    if len(raw) > 8 * 1024 * 1024:
        raise ValueError(f"{label} is too large (maximum 8 MB).")
    return raw


class JarvisBot(discord.Client):
    def __init__(self, settings):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        intents.voice_states = True
        intents.presences = settings.enable_presences
        super().__init__(
            intents=intents,
            allowed_mentions=discord.AllowedMentions(
                everyone=False, roles=False, users=True, replied_user=False
            ),
        )
        self.settings = settings
        state_path = getattr(settings, "state_path", None)
        if not state_path:
            base = getattr(settings, "base_dir", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            state_path = os.path.join(str(base), "jarvis_runtime.json")
        self.runtime = RuntimeState(state_path)
        self._default_ai_settings = {
            key: getattr(self.settings, attr, None)
            for key, (attr, _kind, _low, _high) in AI_FIELDS.items()
        }
        apply_runtime_settings(self.settings, self.runtime)
        self.db = Database(
            self,
            category_name=settings.data_category_name,
            flush_seconds=settings.data_flush_seconds,
            legacy_path=settings.database_path,
        )
        self.memory = ConversationMemory(settings)
        self.session: aiohttp.ClientSession | None = None
        self.router: ModelRouter | None = None
        self.agent: JarvisAgent | None = None
        self.usage = UsageTracker(getattr(settings, "usage_path", None))
        self.web = None
        self.updater = AutoUpdater(self)
        self._updater_started = False
        self.confirmations = ConfirmationManager(settings)
        self.approvals = ApprovalManager(self)
        self.features = Features(self)
        self.music = MusicManager(self)
        self.started_at = utcnow()
        self._seen_ready = False
        self._features_started = False
        self._last_request: dict[tuple[int, int], float] = {}
        self._active_requests: set[tuple[int, int]] = set()
        self._channel_locks: dict[int, asyncio.Lock] = {}
        self._handled_ids: deque[int] = deque()
        self._handled_set: set[int] = set()
        self._sleeping: set[tuple[int, int]] = set()
        self._health_checked = False

    # -- lifecycle ---------------------------------------------------------
    async def setup_hook(self) -> None:
        self.session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=120),
            headers={"User-Agent": "Jarvis/3.5 (Discord bot)"},
        )
        self.router = ModelRouter(self.settings, self.session, usage=self.usage)
        await self.router.initialize(discover=self.settings.auto_discover)
        pinned = self.runtime.get("model.pinned")
        if isinstance(pinned, dict) and pinned.get("provider") and pinned.get("model"):
            try:
                target = self.router.force(str(pinned["provider"]), str(pinned["model"]))
                log.info("Restored pinned model %s", target.label)
            except ValueError:
                log.warning("Saved pinned model is no longer available: %s", pinned)
        self.agent = JarvisAgent(self)

        if getattr(self.settings, "web_enabled", False):
            try:
                from .web import WebPanel

                self.web = WebPanel(self)
                await self.web.start()
            except Exception:
                log.exception("Could not start the web control panel")
                self.web = None

        log.info("Setup complete; %d AI targets loaded", len(self.router.targets))

    async def on_ready(self) -> None:
        if self._seen_ready:
            log.info("Reconnected as %s", self.user)
        else:
            self._seen_ready = True
            self.started_at = utcnow()
            log.info("Jarvis is online as %s (%s)", self.user, self.user.id if self.user else "?")
        try:
            await self.db.initialize()
        except Exception:
            log.exception("Could not initialise the Discord channel data store")
        try:
            await self._startup_health_check()
        except Exception:
            log.exception("Startup health check failed")
        if not self._features_started:
            try:
                await self.features.startup()
                self._features_started = True
            except Exception:
                log.exception("Could not start community features")
        try:
            await self.apply_presence(
                self.runtime.get("presence", {}) or {},
                persist=False,
                log_change=False,
            )
        except Exception:
            log.exception("Could not apply the saved presence")
        if not self._updater_started:
            self._updater_started = True
            self.updater.start()

    async def close(self) -> None:
        if self.updater is not None:
            try:
                await self.updater.stop()
            except Exception:
                log.debug("Updater shutdown failed", exc_info=True)
        if self.web is not None:
            try:
                await self.web.stop()
            except Exception:
                log.debug("Web control panel shutdown failed", exc_info=True)
        try:
            await self.features.stop()
        except Exception:
            log.debug("Shutdown cleanup failed", exc_info=True)
        if self.music is not None:
            for guild in list(self.guilds):
                voice = guild.voice_client
                if voice is not None:
                    try:
                        await voice.disconnect(force=True)
                    except Exception:
                        pass
        if self.session is not None:
            await self.session.close()
        try:
            self.usage.close()
        except Exception:
            log.debug("Usage history shutdown failed", exc_info=True)
        try:
            await self.db.close()
        except Exception:
            log.debug("Data store cleanup failed", exc_info=True)
        await super().close()

    async def on_guild_join(self, guild: discord.Guild) -> None:
        try:
            await self.db.ensure_guild(guild)
        except Exception:
            log.exception("Could not prepare the data store for guild %s", guild.id)

    # -- messages ----------------------------------------------------------
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or self.user is None:
            return

        # Deduplicate by message ID. The gateway can deliver the same event
        # twice (especially with two bot processes), which used to produce two
        # different replies because the guard was keyed by author only.
        if self._already_handled(message.id):
            return

        guild_id = message.guild.id if message.guild else 0
        channel_id = message.channel.id
        self._note_channel_message(message)

        try:
            if await self.confirmations.handle_message(message):
                return
            if await self.approvals.handle_message(message):
                return
        except Exception:
            log.exception("Confirmation/approval handling failed")

        try:
            await self.features.on_message(message)
        except Exception:
            log.exception("Feature message handling failed")

        auto = self.auto_actions_enabled(guild_id)
        addressed = triggers.should_handle(message, self.user, auto_action=auto)
        sleep_key = (guild_id, channel_id)
        sleeping = sleep_key in self._sleeping

        session_active = False
        if not addressed and not sleeping:
            session_active = (
                self.memory.seconds_since(guild_id, channel_id, message.author.id)
                <= max(30.0, self._session_seconds_for(guild_id))
            )

        if not addressed and not session_active:
            return
        if sleeping:
            if not addressed:
                return
            self._sleeping.discard(sleep_key)

        if await self._handle_control_phrase(message):
            return

        author_key = (guild_id, message.author.id)
        if author_key in self._active_requests:
            return
        now = time.monotonic()
        last = self._last_request.get(author_key, 0.0)
        if now - last < max(0.5, self.settings.cooldown_seconds * 0.5):
            return
        self._last_request[author_key] = now
        self._active_requests.add(author_key)

        lock = self._channel_locks.setdefault(channel_id, asyncio.Lock())
        if lock.locked():
            self._active_requests.discard(author_key)
            return

        try:
            async with lock:
                await self._respond(message)
            self.memory.touch(guild_id, channel_id, message.author.id)
        except Exception:
            log.exception("Failed to respond to message")
            try:
                await message.channel.send(
                    "I ran into a problem handling that, sir.",
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except discord.HTTPException:
                pass
        finally:
            self._active_requests.discard(author_key)

    def _already_handled(self, message_id: int) -> bool:
        if message_id in self._handled_set:
            return True
        if len(self._handled_ids) >= 10_000:
            oldest = self._handled_ids.popleft()
            self._handled_set.discard(oldest)
        self._handled_ids.append(message_id)
        self._handled_set.add(message_id)
        return False

    def _note_channel_message(self, message: discord.Message) -> None:
        guild_id = message.guild.id if message.guild else 0
        text = humanize_mentions(
            message.content or "",
            message.guild,
            self.user,
            mentions=getattr(message, "mentions", None),
        )
        author = getattr(message.author, "display_name", str(message.author))
        self.memory.note_channel_message(guild_id, message.channel.id, author, text)

    async def _handle_control_phrase(self, message: discord.Message) -> bool:
        content = message.content or ""
        guild_id = message.guild.id if message.guild else 0
        channel_id = message.channel.id
        author_id = message.author.id

        if FORGET_RE.search(content):
            self.memory.clear(guild_id, channel_id, author_id)
            self.memory.clear_channel(guild_id, channel_id)
            await self._quiet_send(
                message.channel, "I've forgotten this conversation, sir."
            )
            return True

        if SLEEP_RE.search(content):
            self.memory.clear(guild_id, channel_id, author_id)
            self._sleeping.add((guild_id, channel_id))
            await self._quiet_send(
                message.channel,
                "Going quiet. Mention me or use a wake phrase when you need me again.",
            )
            return True

        return False

    def _session_seconds_for(self, guild_id: int) -> float:
        try:
            configured = int(self.db.get_config(guild_id, "session_seconds", 0) or 0)
        except Exception:
            configured = 0
        return float(configured or self.settings.session_seconds or 240)

    def auto_actions_enabled(self, guild_id: int) -> bool:
        """Whether moderation commands work without a wake word in this guild."""
        if not guild_id:
            return self.settings.auto_action_without_wake
        try:
            configured = self.db.get_config(guild_id, "auto_action_without_wake", None)
        except Exception:
            configured = None
        if configured is not None:
            return bool(configured)
        # With one guild there is no ambiguity, so the environment default is
        # safe.  In a multi-guild deployment only the configured home guild
        # inherits the global default; other servers stay mention-only.
        if len(self.guilds) <= 1:
            return self.settings.auto_action_without_wake
        if self.settings.guild_id and guild_id == self.settings.guild_id:
            return self.settings.auto_action_without_wake
        return False

    async def _quiet_send(self, channel, text: str) -> None:
        try:
            for chunk in split_message(text):
                await channel.send(
                    chunk, allowed_mentions=discord.AllowedMentions.none()
                )
        except (discord.HTTPException, AttributeError):
            pass

    async def _respond(self, message: discord.Message) -> None:
        ctx = ActionContext.from_message(self, message)
        ctx.session_seconds = self._session_seconds_for(ctx.guild_id)
        raw_prompt = triggers.strip_trigger(message.content, self.user)
        raw_prompt = humanize_mentions(
            raw_prompt,
            message.guild,
            self.user,
            mentions=getattr(message, "mentions", None),
        )
        ctx.answers_only = triggers.is_capability_question(raw_prompt)
        reply_context = self._reply_context(message)
        prompt = f"{reply_context}\n{raw_prompt}".strip() if reply_context else raw_prompt
        images = await self._images(message)

        if not prompt.strip() and not images:
            await message.channel.send(triggers.empty_prompt_reply())
            return

        async with message.channel.typing():
            reply = await self.agent.respond(ctx, prompt, images) if self.agent else None

        if not reply:
            return
        for index, chunk in enumerate(split_message(reply)):
            try:
                if index == 0 and getattr(message, "guild", None) is not None:
                    await message.reply(
                        chunk,
                        mention_author=False,
                        allowed_mentions=discord.AllowedMentions(
                            everyone=False, roles=False, users=True, replied_user=False
                        ),
                    )
                else:
                    await message.channel.send(chunk)
            except discord.HTTPException:
                break
        self.memory.note_channel_message(
            ctx.guild_id,
            ctx.channel_id,
            getattr(self.user, "display_name", "Jarvis"),
            reply,
        )

    def _reply_context(self, message: discord.Message) -> str:
        resolved = getattr(getattr(message, "reference", None), "resolved", None)
        if resolved is None:
            return ""
        author = getattr(resolved, "author", None)
        name = getattr(author, "display_name", str(author or "someone"))
        content = humanize_mentions(
            getattr(resolved, "content", "") or "",
            message.guild,
            self.user,
            mentions=getattr(resolved, "mentions", None),
        )
        if not content and getattr(resolved, "attachments", None):
            content = "[attachment]"
        return f"(Replying to {name}: {truncate(content, 400)})"

    async def _images(self, message: discord.Message) -> list[ImageInput]:
        images: list[ImageInput] = []
        if not message.attachments:
            return images
        for attachment in message.attachments[: self.settings.max_images]:
            content_type = attachment.content_type or ""
            if not content_type.startswith("image/"):
                continue
            if attachment.size > self.settings.max_image_bytes:
                continue
            try:
                data = await attachment.read()
            except discord.HTTPException:
                continue
            images.append(
                ImageInput(data=data, mime=content_type, name=attachment.filename)
            )
        return images

    # -- control room: presence and profile --------------------------------
    async def apply_presence(
        self,
        data: dict[str, Any],
        *,
        persist: bool = True,
        log_change: bool = True,
    ) -> dict[str, Any]:
        """Change Discord status/activity and remember the choice."""
        current = self.runtime.get("presence", {}) or {}
        presence = coerce_presence(data or {}, current)
        if self.user is None:
            raise RuntimeError("Discord is not connected yet.")
        status_map = {
            "online": discord.Status.online,
            "idle": discord.Status.idle,
            "dnd": discord.Status.dnd,
            "invisible": discord.Status.invisible,
        }
        activity = None
        kind = presence["activity_type"]
        if kind != "none":
            name = presence["activity_text"]
            if kind == "streaming":
                activity = discord.Streaming(name=name, url=presence["stream_url"])
            else:
                types = {
                    "playing": discord.ActivityType.playing,
                    "watching": discord.ActivityType.watching,
                    "listening": discord.ActivityType.listening,
                    "competing": discord.ActivityType.competing,
                }
                activity = discord.Activity(type=types[kind], name=name)
        try:
            await self.change_presence(activity=activity, status=status_map[presence["status"]])
        except discord.HTTPException as exc:
            raise RuntimeError(f"Discord rejected the presence change: {exc}") from exc
        if persist:
            self.runtime.set("presence", presence)
        if log_change:
            detail = (
                "no activity"
                if kind == "none"
                else f"{kind} {presence['activity_text']!r}"
            )
            log.info("Presence updated: %s (%s)", presence["status"], detail)
        return presence

    def profile_dict(self) -> dict[str, Any]:
        user = getattr(self, "user", None)
        avatar = getattr(user, "avatar", None)
        banner = getattr(user, "banner", None)
        display_avatar = getattr(user, "display_avatar", None)
        return {
            "id": str(getattr(user, "id", "") or ""),
            "username": str(getattr(user, "name", "") or ""),
            "display_name": str(getattr(user, "display_name", "") or getattr(user, "name", "") or "Jarvis"),
            "avatar_url": str(getattr(avatar, "url", "") or getattr(display_avatar, "url", "") or "") or None,
            "banner_url": str(getattr(banner, "url", "") or "") or None,
            "bio": str(self.runtime.get("profile.bio", "") or ""),
        }

    async def update_profile(self, data: dict[str, Any]) -> dict[str, Any]:
        """Update username, avatar, banner or bio from the control room."""
        if self.user is None:
            raise RuntimeError("Discord is not connected yet.")
        changed: list[str] = []
        warnings: list[str] = []
        kwargs: dict[str, Any] = {}

        if "username" in data and data.get("username") is not None:
            username = str(data.get("username") or "").strip()
            if not username:
                raise ValueError("Username cannot be empty.")
            if not 2 <= len(username) <= 32:
                raise ValueError("Username must be between 2 and 32 characters.")
            if username != self.user.name:
                kwargs["username"] = username

        if "avatar" in data:
            value = data.get("avatar")
            if value in (None, ""):
                if getattr(self.user, "avatar", None) is not None:
                    kwargs["avatar"] = None
            else:
                kwargs["avatar"] = _decode_image(value, "Avatar")

        if "banner" in data:
            value = data.get("banner")
            if value in (None, ""):
                if getattr(self.user, "banner", None) is not None:
                    kwargs["banner"] = None
            else:
                kwargs["banner"] = _decode_image(value, "Banner")

        if kwargs:
            try:
                await self.user.edit(**kwargs)
            except discord.HTTPException as exc:
                raise RuntimeError(f"Discord rejected the profile change: {exc}") from exc
            if "username" in kwargs:
                changed.append("username")
            if "avatar" in kwargs:
                changed.append("avatar removed" if kwargs["avatar"] is None else "avatar")
            if "banner" in kwargs:
                changed.append("banner removed" if kwargs["banner"] is None else "banner")

        bio_synced: bool | None = None
        if "bio" in data:
            bio = str(data.get("bio") or "").strip()
            if len(bio) > 400:
                raise ValueError("Bio must be 400 characters or fewer.")
            if bio != str(self.runtime.get("profile.bio", "") or ""):
                self.runtime.set("profile.bio", bio)
                changed.append("bio")
                try:
                    await self.http.request(
                        discord.http.Route("PATCH", "/applications/@me"),
                        json={"description": bio},
                    )
                    bio_synced = True
                except Exception as exc:
                    bio_synced = False
                    warnings.append(
                        "Bio saved locally and used in Jarvis's prompt, but Discord did not "
                        f"accept the remote application description ({truncate(str(exc), 160)})."
                    )
                    log.warning("Could not sync application description: %s", exc)

        if changed:
            log.info("Control room updated profile: %s", ", ".join(changed))
        return {
            "ok": True,
            "changed": changed,
            "warnings": warnings,
            "bio_synced": bio_synced,
            "profile": self.profile_dict(),
        }

    # -- auditing ----------------------------------------------------------
    def _guild_channel(self, guild: discord.Guild | None, key: str, fallback_id: int = 0):
        """Resolve a configured channel, but only inside this guild.

        Environment IDs are global; using one in the wrong guild used to leak
        audit entries and approval requests from one server into another.
        """
        if guild is None:
            return None
        try:
            configured = int(self.db.get_config(guild.id, key, 0) or 0)
        except Exception:
            configured = 0
        channel = guild.get_channel(configured) if configured else None
        if channel is not None:
            return channel
        if fallback_id:
            channel = self.get_channel(int(fallback_id))
            if (
                channel is not None
                and getattr(channel, "guild", None) is not None
                and channel.guild.id == guild.id
            ):
                return channel
        return None

    def _guild_log_channel(self, guild: discord.Guild | None):
        if guild is None:
            return None
        channel = self._guild_channel(guild, "log_channel_id", self.settings.log_channel_id)
        if channel is not None:
            return channel
        try:
            config = self.db.get_config(guild.id, "logging", {}) or {}
        except Exception:
            config = {}
        return guild.get_channel(int(config.get("channel_id") or 0))

    async def _startup_health_check(self) -> None:
        if self._health_checked:
            return
        self._health_checked = True
        if self.router is not None and not self.router.targets:
            log.error("Startup health check: no AI models are configured")
        for guild in self.guilds:
            me = guild.me
            if me is None:
                continue
            issues: list[str] = []
            if me.top_role.position <= 1:
                issues.append("my role is at the bottom of the role list")
            required = (
                "send_messages",
                "read_message_history",
                "embed_links",
                "attach_files",
            )
            missing = [
                name
                for name in required
                if not getattr(me.guild_permissions, name, False)
            ]
            if missing:
                issues.append(
                    "missing " + ", ".join(name.replace("_", " ") for name in missing)
                )
            if not issues:
                continue
            log.warning(
                "Startup health check for %s: %s", guild.name, "; ".join(issues)
            )
            channel = self._guild_log_channel(guild)
            if channel is None:
                continue
            embed = discord.Embed(
                title="⚠️ Jarvis startup check",
                description="\n".join(f"- {issue}" for issue in issues),
                colour=discord.Colour.orange(),
            )
            embed.set_footer(text="Ask me “why can’t you …?” for a closer look.")
            try:
                await channel.send(embed=embed)
            except discord.HTTPException:
                pass

    async def record_action(
        self,
        ctx,
        *,
        spec,
        action: str,
        args: dict[str, Any],
        result,
        approver=None,
        risk=Risk.SAFE,
    ) -> None:
        summary = truncate(result.summary or action, 400)
        detail = (
            f"{ctx.author} ({ctx.author_id}) used {spec.name}/{action} in "
            f"#{getattr(ctx.channel, 'name', 'DM')} ({ctx.guild_id}). "
            f"Args: {truncate(str(args), 1200)}. Result: {summary}"
        )
        try:
            self.db.audit(ctx.guild_id, ctx.author_id, f"{spec.name}:{action}", detail)
        except Exception:
            log.debug("Audit write failed", exc_info=True)
        if risk < Risk.LOW:
            return

        channel = self._guild_log_channel(ctx.guild) if ctx.guild is not None else None
        if channel is None and ctx.guild is None and self.settings.log_channel_id:
            channel = self.get_channel(self.settings.log_channel_id)
        if channel is None:
            return

        colour = {
            Risk.LOW: discord.Colour.blurple(),
            Risk.MEDIUM: discord.Colour.gold(),
            Risk.HIGH: discord.Colour.orange(),
            Risk.CRITICAL: discord.Colour.red(),
        }.get(risk, discord.Colour.dark_grey())
        embed = discord.Embed(
            title=f"{'✅' if result.ok else '❌'} {spec.name} · {action}",
            description=truncate(result.summary or "—", 1500),
            colour=colour,
            timestamp=utcnow(),
        )
        embed.add_field(name="Actor", value=f"{ctx.author.mention} (`{ctx.author_id}`)", inline=True)
        embed.add_field(name="Risk", value=risk.name, inline=True)
        embed.add_field(name="Channel", value=getattr(ctx.channel, "mention", "DM"), inline=True)
        if approver is not None:
            embed.add_field(name="Approved by", value=str(approver), inline=True)
        try:
            await channel.send(embed=embed)
        except discord.HTTPException:
            pass

    # -- helpers -----------------------------------------------------------
    @property
    def resolved_ai(self) -> JarvisAgent | None:
        return self.agent

    def current_model(self) -> str | None:
        if self.router is None or self.router.current() is None:
            return None
        return self.router.current().label


__all__ = ["JarvisBot"]
