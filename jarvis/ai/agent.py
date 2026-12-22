"""The agent loop: conversation, tool calling, memory, and failover."""

from __future__ import annotations

import logging

import discord

from ..runner import ActionRunner
from ..util import split_message, truncate
from .prompt import build_simple_system, build_system_prompt
from .router import ModelRouter
from .tools import REGISTRY, ToolRegistry
from .types import AllModelsFailed, ChatMessage, ImageInput, ToolCall

log = logging.getLogger(__name__)


class JarvisAgent:
    def __init__(self, bot):
        self.bot = bot
        self.settings = bot.settings
        self.router: ModelRouter = bot.router
        self.registry: ToolRegistry = REGISTRY
        self.runner = ActionRunner(bot)
        self.memory = bot.memory

    # -- main entry point --------------------------------------------------
    async def respond(self, ctx, text: str, images: list[ImageInput] | None = None) -> str | None:
        text = str(text or "").strip()
        if not text and not images:
            return None

        messages: list[ChatMessage] = []
        for turn in self.memory.history(
            ctx.guild_id,
            ctx.channel_id,
            ctx.author_id,
            seconds=getattr(ctx, "session_seconds", None),
        ):
            messages.append(ChatMessage(role=turn.role, content=turn.content))
        messages.append(ChatMessage(role="user", content=text, images=images or []))

        system = build_system_prompt(ctx, self.settings, self.registry)
        schemas = self.registry.schemas()
        executed_tools = 0
        sent_any = False
        last_result = None
        action_notes: list[str] = []
        terminal_result = None

        async def on_event(event: dict) -> None:
            await self._handle_router_event(ctx, event)

        for _round in range(max(1, self.settings.ai_max_tool_rounds)):
            try:
                response = await self.router.chat(
                    system,
                    messages,
                    schemas,
                    on_event=on_event,
                )
            except AllModelsFailed as exc:
                log.error("%s", exc)
                await self._all_failed(ctx)
                return None

            if response.tool_calls:
                messages.append(
                    ChatMessage(
                        role="assistant",
                        content=response.text,
                        tool_calls=response.tool_calls,
                    )
                )
                for call in response.tool_calls[:6]:
                    executed_tools += 1
                    result = await self._run_tool(ctx, call)
                    last_result = result
                    if result.sent:
                        sent_any = True
                    if result.summary:
                        action_notes.append(f"{call.name}: {truncate(result.summary, 300)}")
                    messages.append(
                        ChatMessage(
                            role="tool",
                            content=result.summary or ("OK" if result.ok else "Failed"),
                            tool_call_id=call.id,
                            tool_name=call.name,
                        )
                    )
                    if result.terminal:
                        terminal_result = result
                        break
                if terminal_result is not None:
                    break
                continue

            final = (response.text or "").strip()

            # A tool already posted its own message. Sending the model's final
            # text as well is how one request produced two replies.
            if sent_any:
                self._remember(ctx, text, None, action_notes)
                return ""

            if final:
                self._remember(ctx, text, final, action_notes)
                return final

            # The model may return an empty message after a tool call. Relay the
            # tool's own summary when it was not posted automatically (for
            # example an information lookup or a no-op), otherwise say done.
            if executed_tools:
                if (
                    last_result is not None
                    and last_result.summary
                    and not last_result.sent
                ):
                    self._remember(ctx, text, last_result.summary, action_notes)
                    return last_result.summary
                final = "Done, sir."
                self._remember(ctx, text, final, action_notes)
                return final
            final = "Done, sir."
            self._remember(ctx, text, final, action_notes)
            return final

        if terminal_result is not None:
            final = (terminal_result.summary or "").strip() or "I can't do that, sir."
            self._remember(ctx, text, final, action_notes)
            return final

        fallback = "I got as far as I could, sir. Ask me to continue if you'd like."
        self._remember(ctx, text, fallback, action_notes)
        return fallback

    def _remember(
        self,
        ctx,
        user_text: str,
        assistant_text: str | None,
        action_notes: list[str],
    ) -> None:
        """Store the turn, including what tools actually did.

        Without the action note the model forgets it just posted a profile or
        changed a nickname, which is how it later denies having mentioned a
        member at all.
        """
        self.memory.add_user(ctx.guild_id, ctx.channel_id, ctx.author_id, user_text)
        content = str(assistant_text or "").strip()
        if action_notes:
            note = "Actions I took this turn: " + "; ".join(action_notes)
            content = f"{note}\n{content}".strip() if content else note
        if content:
            self.memory.add_assistant(ctx.guild_id, ctx.channel_id, ctx.author_id, content)

    async def _run_tool(self, ctx, call: ToolCall):
        spec = self.registry.get(call.name)
        if spec is None:
            from .tools import ToolResult

            return ToolResult.error(f"I don't have a tool called `{call.name}`, sir.")
        try:
            return await self.runner.execute(ctx, spec, call.arguments)
        except Exception as exc:
            log.exception("Tool execution failed: %s", call.name)
            from .tools import ToolResult

            return ToolResult.error(f"I couldn't complete that, sir: {exc}")

    # -- quick text generation (used by utility actions) -------------------
    async def simple(
        self,
        prompt: str,
        *,
        system: str | None = None,
        max_tokens: int = 900,
        temperature: float = 0.4,
    ) -> str:
        return await self.router.complete(
            system or build_simple_system(),
            prompt,
            max_tokens=max_tokens,
            temperature=temperature,
        )

    # -- provider events ---------------------------------------------------
    async def _handle_router_event(self, ctx, event: dict) -> None:
        kind = event.get("type")
        if kind == "switch" and self.settings.announce_model_switches:
            old = event.get("from", "model")
            new = event.get("to") or "the next model"
            reason = event.get("error", "unavailable")
            quota = " (quota exhausted)" if event.get("quota") else ""
            await _quiet_send(
                ctx.channel,
                f"⚠️ `{old}` is unavailable{quota}. Switching to `{new}`.",
            )
        elif kind == "recovered" and self.settings.announce_model_switches:
            # Only announce recovery if it follows a visible switch. Keep this
            # subtle to avoid spamming.
            log.info("AI recovered on %s", event.get("to"))
        elif kind == "failure":
            log.warning("AI model failure: %s", event.get("error"))

    async def _all_failed(self, ctx) -> None:
        attempts = []
        for status in self.router.status():
            if status.last_error:
                attempts.append(f"`{status.label}`: {status.last_error[:120]}")
        detail = "\n".join(attempts[-5:])
        message = "❌ Every configured AI model is unavailable right now, sir."
        if detail:
            message += f"\n{detail}"
        message += "\nI'll try again on your next message."
        await _quiet_send(ctx.channel, message)
        if self.settings.shutdown_on_total_failure:
            await self.bot.close()


async def _quiet_send(channel, text: str) -> None:
    try:
        for chunk in split_message(text):
            await channel.send(chunk, allowed_mentions=discord.AllowedMentions.none())
    except (discord.HTTPException, AttributeError):
        pass
