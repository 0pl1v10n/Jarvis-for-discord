"""The one place where AI-requested actions are authorized and executed."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import discord

from .ai.tools import ActionMeta, Risk, ToolResult, ToolSpec, coerce_args
from .permissions import authorize
from .util import truncate

log = logging.getLogger(__name__)


class ActionRunner:
    def __init__(self, bot):
        self.bot = bot

    async def execute(self, ctx, spec: ToolSpec, args: dict[str, Any]) -> ToolResult:
        schema = spec.parameters or {}
        args = coerce_args(schema, args or {})

        action: str | None = None
        if spec.actions:
            action = str(args.get("action") or spec.default_action or "").strip().lower()
            if not action:
                return ToolResult.error(
                    f"Please specify an action for `{spec.name}`. Allowed: {', '.join(spec.actions)}."
                )
            if action not in spec.actions:
                return ToolResult.error(
                    f"`{action}` is not a valid action for `{spec.name}`. "
                    f"Allowed: {', '.join(spec.actions)}."
                )

        if spec.requires_guild and ctx.guild is None:
            return ToolResult.error("That action only works inside a server, sir.")

        meta = spec.meta_for(action)

        # Capability questions ("can you add roles?") are questions, not
        # instructions.  Do not mutate anything until the user names a target.
        if getattr(ctx, "answers_only", False) and meta.risk >= Risk.MEDIUM:
            return ToolResult.denied(
                "Yes — I can do that. Tell me exactly which member, role, or channel "
                "you want changed, and I'll carry it out."
            )

        # Catch missing bot permissions before a confirmation prompt is shown.
        missing = self._missing_bot_permissions(ctx, meta)
        if missing:
            return ToolResult.denied(missing)

        decision = authorize(ctx, meta)
        approver = None

        if not decision.allowed:
            if decision.needs_approval and ctx.guild is not None:
                description = self._describe(spec, action, args, ctx)
                approved, approver = await ctx.bot.approvals.request(
                    ctx,
                    "Approval needed",
                    description,
                    meta.permission,
                    risk=meta.risk,
                )
                if not approved:
                    return ToolResult.denied("That request was not approved, sir.")
            else:
                return ToolResult.denied(
                    self._denial_with_remedy(ctx, meta, decision.reason)
                )

        if meta.confirm:
            description = self._describe(spec, action, args, ctx)
            approved = await ctx.bot.confirmations.confirm(
                ctx,
                "Please confirm",
                description,
                risk=meta.risk,
            )
            if not approved:
                return ToolResult.denied("Cancelled, sir.")

        try:
            result = await asyncio.wait_for(
                spec.handler(ctx, args),
                timeout=float(90),
            )
        except asyncio.TimeoutError:
            result = ToolResult.error("That took too long and was cancelled, sir.")
        except discord.Forbidden as exc:
            result = ToolResult.denied(
                "Discord refused the action because I'm missing a permission "
                f"(error {getattr(exc, 'code', '50013')}). Grant me the needed "
                "permission and try again."
            )
        except discord.HTTPException as exc:
            result = ToolResult.error(f"Discord rejected that action, sir: {truncate(exc, 200)}")
        except (ValueError, KeyError, TypeError) as exc:
            result = ToolResult.error(f"I couldn't do that, sir: {truncate(exc, 250)}")
        except Exception as exc:
            log.exception("Tool %s failed", spec.name)
            result = ToolResult.error(f"I ran into a problem, sir: {truncate(exc, 250)}")

        if not isinstance(result, ToolResult):
            if isinstance(result, str):
                result = ToolResult.success(result, visible=True)
            elif result is None:
                result = ToolResult.success("Done.")
            else:
                result = ToolResult.success(str(result), visible=True)

        await self.bot.record_action(
            ctx,
            spec=spec,
            action=action or spec.name,
            args=args,
            result=result,
            approver=approver,
            risk=meta.risk,
        )
        return result

    def _perm_names(self, permission) -> tuple[str, ...]:
        if not permission:
            return ()
        if isinstance(permission, str):
            return (permission,)
        return tuple(permission)

    def _missing_bot_permissions(self, ctx, meta: ActionMeta) -> str | None:
        if ctx.guild is None or not meta.bot_permission:
            return None
        me = getattr(ctx.guild, "me", None)
        if me is None:
            return None
        perms = me.guild_permissions
        if perms.administrator:
            return None
        names = self._perm_names(meta.bot_permission)
        missing = [name for name in names if not getattr(perms, name, False)]
        if not missing:
            return None
        labels = ", ".join(f"**{name.replace('_', ' ')}**" for name in missing)
        return (
            f"I can't do that — I'm missing the {labels} permission in this server. "
            "Grant it to my role and try again."
        )

    def _denial_with_remedy(self, ctx, meta: ActionMeta, reason: str) -> str:
        text = str(reason or "").strip()
        if meta.permission and "permission" in text.lower() and "grant" not in text.lower():
            text += " An administrator can grant it in Server Settings → Roles."
        return text

    def _describe(self, spec: ToolSpec, action: str | None, args: dict[str, Any], ctx) -> str:
        bits: list[str] = [f"**{spec.name.replace('_', ' ').title()}**"]
        if action:
            bits.append(f"`{action}`")

        for key in (
            "user",
            "member",
            "role",
            "channel",
            "name",
            "nickname",
            "reason",
            "duration",
            "minutes",
            "seconds",
            "amount",
            "limit",
            "prize",
            "title",
            "url",
            "message",
            "text",
            "topic",
        ):
            value = args.get(key)
            if value not in (None, "", []):
                bits.append(f"{key}: `{truncate(discord.utils.escape_markdown(str(value)), 140)}`")

        if action in {"nuke", "delete", "ban", "kick", "purge", "bulk_delete", "delete_role", "delete_channel"}:
            bits.append("\n⚠️ **This cannot be undone.**")
        return " ".join(bits)


__all__ = ["ActionRunner"]
