"""Jarvis v3 Discord client."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import deque
from typing import Any

import aiohttp
import discord
from discord import app_commands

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
        self.tree = app_commands.CommandTree(self)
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
            headers={"User-Agent": "Jarvis/2.0 (Discord bot)"},
        )
        self.router = ModelRouter(self.settings, self.session, usage=self.usage)
        await self.router.initialize(discover=self.settings.auto_discover)
        self.agent = JarvisAgent(self)

        if getattr(self.settings, "web_enabled", False):
            try:
                from .web import WebPanel

                self.web = WebPanel(self)
                await self.web.start()
            except Exception:
                log.exception("Could not start the web control panel")
                self.web = None

        from .slash import setup_commands

        await setup_commands(self)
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
            await self.change_presence(
                activity=discord.Activity(
                    type=discord.ActivityType.listening,
                    name="“Jarvis” — at your service",
                ),
                status=discord.Status.online,
            )
        except Exception:
            pass
        if not getattr(self, "_synced", False):
            try:
                if self.settings.guild_id:
                    guild = discord.Object(id=self.settings.guild_id)
                    self.tree.copy_global_to(guild=guild)
                    await self.tree.sync(guild=guild)
                else:
                    await self.tree.sync()
                self._synced = True
                log.info("Slash commands synced")
            except Exception:
                log.exception("Slash command sync failed")

    async def close(self) -> None:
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
