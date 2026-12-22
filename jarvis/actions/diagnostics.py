"""Conversational diagnostics.

There is deliberately no ``/doctor`` command: the owner just asks Jarvis why
something is not working and the model calls this tool.
"""

from __future__ import annotations

import discord

from ..ai.tools import Risk, action, tool
from ..util import truncate
from .helpers import ok

DIAG_ACTIONS = {
    "overview": action(Risk.SAFE),
    "permissions": action(Risk.SAFE),
    "hierarchy": action(Risk.SAFE),
    "channel": action(Risk.SAFE),
    "ai": action(Risk.SAFE),
    "last_action": action(Risk.SAFE),
}

DIAG_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": list(DIAG_ACTIONS)},
        "limit": {
            "type": "integer",
            "description": "Number of recent audit entries to show (default 5)",
        },
    },
    "required": ["action"],
}

IMPORTANT_BOT_PERMISSIONS = (
    "administrator",
    "manage_guild",
    "manage_channels",
    "manage_roles",
    "manage_nicknames",
    "manage_messages",
    "manage_threads",
    "moderate_members",
    "kick_members",
    "ban_members",
    "view_audit_log",
    "embed_links",
    "attach_files",
    "read_message_history",
    "send_messages",
    "move_members",
    "mute_members",
    "deafen_members",
    "manage_expressions",
    "manage_webhooks",
    "manage_events",
)


def _permission_report(ctx) -> str:
    guild = ctx.guild
    if guild is None:
        return "That only works inside a server, sir."
    me = guild.me
    if me is None:
        return "I can't inspect my own permissions right now, sir."
    perms = me.guild_permissions
    have = [name for name in IMPORTANT_BOT_PERMISSIONS if getattr(perms, name, False)]
    missing = [name for name in IMPORTANT_BOT_PERMISSIONS if not getattr(perms, name, False)]
    return (
        f"My top role is **{me.top_role.name}** (position {me.top_role.position}). "
        f"Administrator: {'yes' if perms.administrator else 'no'}.\n"
        f"I have: {', '.join(have) or 'none of the key permissions'}.\n"
        f"I'm missing: {', '.join(missing) or 'nothing important'}."
    )


def _hierarchy_report(ctx) -> str:
    guild = ctx.guild
    me = getattr(guild, "me", None) if guild else None
    if guild is None or me is None:
        return "That only works inside a server, sir."
    above = [
        role
        for role in guild.roles
        if not role.is_default() and role.position > me.top_role.position
    ]
    above.sort(key=lambda role: role.position)
    if not above:
        return f"My role **{me.top_role.name}** is above every other role, so hierarchy is not blocking me."
    return (
        f"My top role is **{me.top_role.name}** (position {me.top_role.position}). "
        "These roles are above me and I cannot act on members who have them: "
        + ", ".join(f"**{role.name}** (position {role.position})" for role in above)
        + "."
    )


def _channel_report(ctx) -> str:
    channel = ctx.channel
    me = getattr(ctx.guild, "me", None) if ctx.guild else None
    if channel is None or me is None or not hasattr(channel, "permissions_for"):
        return "I can't inspect this channel, sir."
    perms = channel.permissions_for(me)
    wanted = (
        "view_channel",
        "send_messages",
        "read_message_history",
        "embed_links",
        "attach_files",
        "manage_messages",
        "add_reactions",
    )
    missing = [name for name in wanted if not getattr(perms, name, False)]
    if not missing:
        return f"I have all the normal channel permissions in {getattr(channel, 'mention', 'this channel')}."
    return (
        f"In {getattr(channel, 'mention', 'this channel')} I'm missing: "
        + ", ".join(f"**{name.replace('_', ' ')}**" for name in missing)
        + "."
    )


def _ai_report(ctx) -> str:
    statuses = ctx.router.status() if ctx.router is not None else []
    if not statuses:
        return "No AI models are configured, sir."
    lines = []
    for status in statuses[:12]:
        if status.disabled:
            state = "disabled"
        elif status.cooling:
            state = f"cooling down ({status.cooldown_seconds}s)"
        else:
            state = "available"
        suffix = f" — {truncate(status.last_error, 120)}" if status.last_error else ""
        marker = " (current)" if status.current else ""
        lines.append(f"- `{status.label}`{marker}: {state}{suffix}")
    return "AI model status:\n" + "\n".join(lines)


def _last_action_report(ctx, limit: int) -> str:
    rows = ctx.db.recent_audit(ctx.guild_id, limit=limit)
    if not rows:
        return "I haven't recorded any actions in this server, sir."
    lines = []
    for row in rows:
        actor_id = row.get("user_id")
        member = ctx.guild.get_member(int(actor_id)) if ctx.guild and actor_id else None
        actor = member.display_name if member is not None else f"user {actor_id or '?'}"
        lines.append(
            f"- `#{row.get('id')}` **{row.get('action')}** by {actor}: "
            f"{truncate(row.get('detail'), 400)}"
        )
    return "My most recent recorded actions:\n" + "\n".join(lines)


@tool(
    "diagnose",
    "Explain why something is not working: my permissions, role hierarchy, this "
    "channel's permissions, AI model health, or the last actions I recorded. Use it "
    "for questions like “why can’t you change nicknames?”, “check your permissions”, "
    "or “what did you just do?”.",
    DIAG_SCHEMA,
    category="utility",
    actions=DIAG_ACTIONS,
)
async def diagnose(ctx, args):
    operation = str(args.get("action") or "overview").lower()
    limit = max(1, min(20, int(args.get("limit") or 5)))

    if operation == "permissions":
        return ok(_permission_report(ctx))
    if operation == "hierarchy":
        return ok(_hierarchy_report(ctx))
    if operation == "channel":
        return ok(_channel_report(ctx))
    if operation == "ai":
        return ok(_ai_report(ctx))
    if operation == "last_action":
        return ok(_last_action_report(ctx, limit))

    return ok(
        "\n\n".join(
            (
                _permission_report(ctx),
                _hierarchy_report(ctx),
                _channel_report(ctx),
                _ai_report(ctx),
            )
        )
    )


__all__ = ["diagnose"]
