"""Per-guild settings, configured conversationally.

Environment values are home-guild defaults.  These settings let the owner say
“Jarvis, turn off auto-actions in this server” or “set the log channel to
#mod-log”, and they are stored per guild so one server cannot affect another.
"""

from __future__ import annotations

import discord

from ..ai.tools import Risk, action, tool
from .helpers import (
    boolean,
    category_or_error,
    channel_or_error,
    fail,
    int_between,
    role_or_error,
    sent,
)

ACTIONS = {
    "show": action(Risk.SAFE),
    "set_auto_actions": action(Risk.MEDIUM, permission="manage_guild", confirm=True),
    "set_log_channel": action(Risk.MEDIUM, permission="manage_guild", confirm=True),
    "set_approval_channel": action(Risk.MEDIUM, permission="manage_guild", confirm=True),
    "set_mod_role": action(Risk.MEDIUM, permission="manage_guild", confirm=True),
    "set_admin_role": action(Risk.MEDIUM, permission="manage_guild", confirm=True),
    "set_game_category": action(Risk.MEDIUM, permission="manage_guild", confirm=True),
    "set_session_seconds": action(Risk.LOW, permission="manage_guild", confirm=True),
}

SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": list(ACTIONS)},
        "enabled": {"type": "boolean", "description": "Turn the setting on or off"},
        "channel": {"type": "string", "description": "Channel name or #mention"},
        "role": {"type": "string", "description": "Role name or @mention"},
        "category": {"type": "string", "description": "Category name"},
        "seconds": {
            "type": "integer",
            "description": "Conversation follow-up window in seconds (30-86400)",
        },
    },
    "required": ["action"],
}

KEYS = {
    "set_log_channel": "log_channel_id",
    "set_approval_channel": "approval_channel_id",
    "set_mod_role": "mod_role_id",
    "set_admin_role": "admin_role_id",
    "set_game_category": "game_category_id",
}


def _summary(ctx) -> str:
    guild = ctx.guild
    gid = ctx.guild_id

    def channel_name(key: str) -> str:
        channel_id = int(ctx.db.get_config(gid, key, 0) or 0)
        channel = guild.get_channel(channel_id) if channel_id else None
        return getattr(channel, "mention", "not set") if channel is not None else "not set"

    def role_name(key: str) -> str:
        role_id = int(ctx.db.get_config(gid, key, 0) or 0)
        role = guild.get_role(role_id) if role_id else None
        return f"@{role.name}" if role is not None else "not set"

    auto = ctx.db.get_config(gid, "auto_action_without_wake", None)
    auto_text = (
        "on" if auto is True else "off" if auto is False else "home default"
    )
    seconds = ctx.db.get_config(gid, "session_seconds", None)
    return (
        f"Settings for **{guild.name}**:\n"
        f"- Auto-actions without a wake word: **{auto_text}**\n"
        f"- Log channel: {channel_name('log_channel_id')}\n"
        f"- Approval channel: {channel_name('approval_channel_id')}\n"
        f"- Moderator role: {role_name('mod_role_id')}\n"
        f"- Administrator role: {role_name('admin_role_id')}\n"
        f"- Game category: {channel_name('game_category_id')}\n"
        f"- Follow-up session: {seconds or 'home default'} seconds"
    )


@tool(
    "guild_settings",
    "Show or change settings for this server only: auto-actions without a wake word, "
    "log channel, approval channel, moderator/administrator roles, game category, and "
    "the conversation follow-up window.",
    SCHEMA,
    category="server",
    actions=ACTIONS,
)
async def guild_settings(ctx, args):
    operation = str(args["action"]).lower()
    guild = ctx.guild
    gid = ctx.guild_id
    if guild is None:
        return fail("That only works inside a server, sir.")

    if operation == "show":
        await ctx.say(_summary(ctx))
        return sent("Showed this server's settings.")

    if operation == "set_auto_actions":
        current = bool(ctx.db.get_config(gid, "auto_action_without_wake", False))
        value = boolean(args.get("enabled"), not current)
        ctx.db.set_config(gid, "auto_action_without_wake", value)
        message = (
            f"Automatic moderation actions without a wake word are now "
            f"**{'on' if value else 'off'}** in this server."
        )
        await ctx.say(message)
        return sent(message)

    if operation == "set_session_seconds":
        current = int(ctx.db.get_config(gid, "session_seconds", 0) or 0)
        value = int_between(args.get("seconds"), 30, 86400, current or 240)
        ctx.db.set_config(gid, "session_seconds", value)
        message = f"Follow-up conversation now lasts **{value} seconds** in this server."
        await ctx.say(message)
        return sent(message)

    key = KEYS.get(operation)
    if key is None:
        return fail(f"I don't know how to `{operation}` settings, sir.")

    if operation in {"set_log_channel", "set_approval_channel"}:
        channel, error = channel_or_error(ctx, args.get("channel"), default_current=True)
        if error:
            return error
        if not isinstance(channel, discord.TextChannel):
            return fail("Pick a text channel, sir.")
        ctx.db.set_config(gid, key, channel.id)
        if operation == "set_log_channel":
            logging_config = dict(ctx.db.get_config(gid, "logging", {}) or {})
            logging_config["channel_id"] = channel.id
            ctx.db.set_config(gid, "logging", logging_config)
        message = f"Set the {operation.replace('set_', '').replace('_', ' ')} to {channel.mention}."
        await ctx.say(message)
        return sent(message)

    if operation in {"set_mod_role", "set_admin_role"}:
        role, error = role_or_error(ctx, args.get("role"))
        if error:
            return error
        ctx.db.set_config(gid, key, role.id)
        message = f"Set the {operation.replace('set_', '').replace('_', ' ')} to {role.mention}."
        await ctx.say(message)
        return sent(message)

    category, error = category_or_error(ctx, args.get("category"))
    if error:
        return error
    if category is None:
        return fail("Tell me which category to use, sir.")
    ctx.db.set_config(gid, key, category.id)
    message = f"Set the game category to **{category.name}**."
    await ctx.say(message)
    return sent(message)


__all__ = ["guild_settings"]
