"""Local web control panel.

The panel is deliberately small and dependency-free: aiohttp serves one HTML
page plus a handful of JSON endpoints, and the page draws its own charts with
inline SVG.  Nothing is loaded from a CDN, so it also works on an air-gapped
machine.

Security defaults:

* bind to ``127.0.0.1`` only;
* if ``JARVIS_WEB_TOKEN`` is set, every request needs it (browser cookie or
  ``Authorization: Bearer``);
* exposing the panel on a non-loopback address without a token is refused;
* mutating requests must carry ``X-Requested-With: jarvis-web``, which blocks
  simple cross-site form posts.
"""

from __future__ import annotations

import hmac
import json
import logging
import time
from pathlib import Path
from typing import Any

from aiohttp import web

from ..logging_setup import recent_logs
from ..util import utcnow

log = logging.getLogger(__name__)

PANEL_FILE = Path(__file__).with_name("panel.html")
LOOPBACK = {"127.0.0.1", "localhost", "::1", ""}
COOKIE = "jarvis_web"


def _json(data: Any, status: int = 200) -> web.Response:
    return web.json_response(data, status=status, dumps=lambda value: json.dumps(value))


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _channel_type(channel: Any) -> str:
    kind = getattr(channel, "type", None)
    name = getattr(kind, "name", "")
    return str(name or kind or "text")


class WebPanel:
    def __init__(self, bot):
        self.bot = bot
        self.settings = bot.settings
        self.host = (getattr(self.settings, "web_host", "127.0.0.1") or "127.0.0.1").strip()
        self.port = max(1, min(65535, int(getattr(self.settings, "web_port", 8787) or 8787)))
        self.token = (getattr(self.settings, "web_token", "") or "").strip()
        self.app: web.Application | None = None
        self.runner: web.AppRunner | None = None
        self.site: web.TCPSite | None = None
        self.started_at = time.time()

    # -- lifecycle ---------------------------------------------------------
    async def start(self) -> None:
        if not self.token and self.host not in LOOPBACK:
            raise RuntimeError(
                "Refusing to expose the web panel on "
                f"{self.host} without JARVIS_WEB_TOKEN. Set a token or bind to 127.0.0.1."
            )

        app = web.Application(middlewares=[self._middleware])
        app.router.add_get("/", self._index)
        app.router.add_get("/api/health", self._health)
        app.router.add_get("/api/summary", self._summary)
        app.router.add_get("/api/models", self._models)
        app.router.add_get("/api/usage", self._usage)
        app.router.add_get("/api/guilds", self._guilds)
        app.router.add_get("/api/logs", self._logs)
        app.router.add_post("/api/models/select", self._select_model)
        app.router.add_post("/api/models/state", self._model_state)
        app.router.add_post("/api/models/reset", self._reset_model)
        app.router.add_post("/api/guilds/{guild_id}", self._update_guild)
        self.app = app

        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, self.host, self.port)
        await self.site.start()
        log.info("Web control panel: http://%s:%d", self.host, self.port)

    async def stop(self) -> None:
        if self.runner is not None:
            await self.runner.cleanup()
            self.runner = None
            self.site = None
            self.app = None

    # -- auth --------------------------------------------------------------
    @web.middleware
    async def _middleware(self, request: web.Request, handler):
        if request.path == "/api/health":
            return await handler(request)

        if request.method == "POST":
            if request.headers.get("X-Requested-With") != "jarvis-web":
                return _json({"error": "Missing X-Requested-With header."}, 403)

        if self.token:
            supplied = ""
            header = request.headers.get("Authorization", "")
            if header.lower().startswith("bearer "):
                supplied = header[7:].strip()
            if not supplied:
                supplied = request.query.get("token", "")
            if not supplied:
                supplied = request.cookies.get(COOKIE, "")
            if not hmac.compare_digest(supplied, self.token):
                if request.path.startswith("/api/"):
                    return _json({"error": "Unauthorized. Provide the panel token."}, 401)
                return web.Response(
                    text=self._login_page(),
                    content_type="text/html",
                    status=401,
                )

            if request.path == "/" and request.query.get("token"):
                response = web.HTTPFound("/")
                self._set_cookie(response)
                return response

        return await handler(request)

    def _set_cookie(self, response: web.StreamResponse) -> None:
        response.set_cookie(
            COOKIE,
            self.token,
            httponly=True,
            samesite="Strict",
            max_age=60 * 60 * 24 * 30,
        )

    def _login_page(self) -> str:
        return """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Jarvis · sign in</title>
<style>
  :root { color-scheme: dark; }
  body { margin:0; min-height:100vh; display:grid; place-items:center;
         font:15px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;
         background:#0b0d14; color:#e7eaf3; }
  form { width:min(360px,90vw); padding:28px; border-radius:16px;
         background:#121522; border:1px solid #232838; box-shadow:0 18px 50px #0008; }
  h1 { margin:0 0 6px; font-size:20px; }
  p { margin:0 0 18px; color:#8f98ad; font-size:13px; }
  input { width:100%; box-sizing:border-box; padding:11px 13px; border-radius:9px;
          border:1px solid #2c3348; background:#0b0d14; color:#e7eaf3; font:inherit; }
  button { width:100%; margin-top:12px; padding:11px; border:0; border-radius:9px;
           background:#6d5dfc; color:#fff; font:600 14px inherit; cursor:pointer; }
</style></head><body>
<form method="get" action="/">
  <h1>🤵 Jarvis control</h1>
  <p>Enter the panel token from <code>JARVIS_WEB_TOKEN</code>.</p>
  <input name="token" type="password" autofocus autocomplete="current-password" placeholder="Panel token">
  <button type="submit">Unlock</button>
</form></body></html>"""

    # -- pages -------------------------------------------------------------
    async def _index(self, request: web.Request) -> web.Response:
        try:
            html = PANEL_FILE.read_text(encoding="utf-8")
        except OSError:
            return web.Response(text="panel.html is missing", status=500)
        response = web.Response(text=html, content_type="text/html")
        if self.token:
            self._set_cookie(response)
        return response

    async def _health(self, request: web.Request) -> web.Response:
        return _json(
            {
                "ok": True,
                "uptime": round(time.time() - self.started_at, 1),
                "bot": self._bot_name(),
            }
        )

    # -- data --------------------------------------------------------------
    def _bot_name(self) -> str:
        user = getattr(self.bot, "user", None)
        return str(getattr(user, "display_name", "") or getattr(user, "name", "") or "Jarvis")

    def _bot_id(self) -> str:
        user = getattr(self.bot, "user", None)
        return str(getattr(user, "id", "") or "")

    def _guilds_list(self) -> list[Any]:
        return list(getattr(self.bot, "guilds", []) or [])

    def _guild_row(self, guild: Any) -> dict[str, Any]:
        guild_id = _safe_int(getattr(guild, "id", 0))
        db = getattr(self.bot, "db", None)
        settings = getattr(self.bot, "settings", None)

        def config(key: str, default: Any = None) -> Any:
            try:
                return db.get_config(guild_id, key, default)
            except Exception:
                return default

        auto_actions = bool(self.bot.auto_actions_enabled(guild_id))
        auto_configured = config("auto_action_without_wake", None) is not None
        try:
            session_seconds = int(self.bot._session_seconds_for(guild_id))
        except Exception:
            session_seconds = int(getattr(settings, "session_seconds", 240) or 240)

        channels = []
        categories = []
        for channel in getattr(guild, "channels", []) or []:
            kind = _channel_type(channel)
            row = {"id": str(channel.id), "name": str(channel.name), "type": kind}
            if kind in {"category"}:
                categories.append(row)
            elif kind in {"text", "news", "forum", "voice", "stage_voice"}:
                channels.append(row)
        channels.sort(key=lambda row: row["name"].lower())
        categories.sort(key=lambda row: row["name"].lower())

        roles = [
            {"id": str(role.id), "name": str(role.name), "managed": bool(getattr(role, "managed", False))}
            for role in getattr(guild, "roles", []) or []
            if not getattr(role, "is_default", lambda: False)()
        ]
        roles.sort(key=lambda row: row["name"].lower())

        icon = getattr(guild, "icon", None)
        return {
            "id": str(guild_id),
            "name": str(getattr(guild, "name", "") or guild_id),
            "icon": str(icon.url) if icon else None,
            "members": len(getattr(guild, "members", []) or []),
            "owner_id": str(getattr(guild, "owner_id", "") or ""),
            "settings": {
                "auto_actions": auto_actions,
                "auto_actions_configured": auto_configured,
                "session_seconds": session_seconds,
                "log_channel_id": str(config("log_channel_id", 0) or 0),
                "approval_channel_id": str(config("approval_channel_id", 0) or 0),
                "mod_role_id": str(config("mod_role_id", 0) or 0),
                "admin_role_id": str(config("admin_role_id", 0) or 0),
                "game_category_id": str(config("game_category_id", 0) or 0),
            },
            "channels": channels,
            "categories": categories,
            "roles": roles,
        }

    async def _summary(self, request: web.Request) -> web.Response:
        bot = self.bot
        router = getattr(bot, "router", None)
        statuses = router.status() if router is not None else []
        current = None
        if router is not None and router.current() is not None:
            current = router.current().label
        started = getattr(bot, "started_at", None)
        try:
            uptime = (utcnow() - started).total_seconds() if started else 0.0
        except Exception:
            uptime = 0.0
        guilds = self._guilds_list()
        usage = getattr(bot, "usage", None)
        snapshot = usage.snapshot(24) if usage is not None else {"summary": {}, "totals": []}
        providers = []
        settings = getattr(bot, "settings", None)
        for provider in getattr(settings, "providers", []) or []:
            providers.append(
                {
                    "name": provider.name,
                    "label": provider.display,
                    "configured": provider.configured,
                    "discover": provider.discover,
                    "models": list(provider.models),
                }
            )
        return _json(
            {
                "bot": {
                    "name": self._bot_name(),
                    "id": self._bot_id(),
                    "uptime": round(uptime, 1),
                    "latency_ms": round(float(getattr(bot, "latency", 0.0) or 0.0) * 1000, 1),
                    "guilds": len(guilds),
                    "members": sum(len(getattr(g, "members", []) or []) for g in guilds),
                    "channels": sum(len(getattr(g, "channels", []) or []) for g in guilds),
                    "started_at": started.isoformat() if started else None,
                },
                "ai": {
                    "current": current,
                    "targets": len(statuses),
                    "healthy": sum(
                        1 for row in statuses if not row.disabled and not row.cooling
                    ),
                    "providers": providers,
                },
                "usage": snapshot.get("summary", {}),
                "models": [
                    {
                        "label": row.label,
                        "provider": row.provider,
                        "model": row.model,
                        "current": row.current,
                        "disabled": row.disabled,
                        "cooling": row.cooling,
                        "failures": row.failures,
                        "last_error": row.last_error,
                    }
                    for row in statuses
                ],
                "web": {"host": self.host, "port": self.port, "auth": bool(self.token)},
            }
        )

    async def _models(self, request: web.Request) -> web.Response:
        router = getattr(self.bot, "router", None)
        if router is None:
            return _json({"current": None, "chain": [], "available": [], "providers": []})
        current = router.current().label if router.current() is not None else None
        chain = [
            {
                "label": row.label,
                "provider": row.provider,
                "model": row.model,
                "current": row.current,
                "disabled": row.disabled,
                "cooling": row.cooling,
                "cooldown_seconds": row.cooldown_seconds,
                "failures": row.failures,
                "last_error": row.last_error,
            }
            for row in router.status()
        ]
        available = []
        for row in router.available():
            available.append(
                {
                    "provider": row["provider"],
                    "model": row["model"],
                    "discovered": bool(row["discovered"]),
                    "in_chain": any(
                        item["provider"] == row["provider"] and item["model"] == row["model"]
                        for item in chain
                    ),
                }
            )
        providers = []
        for provider in getattr(self.settings, "providers", []) or []:
            providers.append(
                {
                    "name": provider.name,
                    "label": provider.display,
                    "configured": provider.configured,
                    "discover": provider.discover,
                    "models": list(provider.models),
                }
            )
        return _json({"current": current, "chain": chain, "available": available, "providers": providers})

    async def _usage(self, request: web.Request) -> web.Response:
        usage = getattr(self.bot, "usage", None)
        if usage is None:
            return _json({"error": "Usage tracking is not available."}, 503)
        hours = _safe_int(request.query.get("hours"), 24)
        bucket = _safe_int(request.query.get("bucket"), 60)
        return _json(usage.snapshot(hours, bucket_minutes=bucket))

    async def _guilds(self, request: web.Request) -> web.Response:
        return _json({"guilds": [self._guild_row(guild) for guild in self._guilds_list()]})

    async def _logs(self, request: web.Request) -> web.Response:
        limit = _safe_int(request.query.get("limit"), 200)
        level = request.query.get("level") or None
        return _json({"logs": recent_logs(limit, level)})

    # -- mutations ---------------------------------------------------------
    async def _body(self, request: web.Request) -> dict[str, Any]:
        try:
            data = await request.json()
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    async def _select_model(self, request: web.Request) -> web.Response:
        router = getattr(self.bot, "router", None)
        if router is None:
            return _json({"error": "The AI router is not ready."}, 503)
        data = await self._body(request)
        provider = str(data.get("provider") or "").strip()
        model = str(data.get("model") or "").strip()
        if not provider or not model:
            return _json({"error": "Provide both provider and model."}, 400)
        try:
            target = router.force(provider, model)
        except ValueError as exc:
            return _json({"error": str(exc)}, 400)
        log.info("Web panel switched model to %s", target.label)
        return _json({"ok": True, "current": target.label})

    async def _model_state(self, request: web.Request) -> web.Response:
        router = getattr(self.bot, "router", None)
        if router is None:
            return _json({"error": "The AI router is not ready."}, 503)
        data = await self._body(request)
        provider = str(data.get("provider") or "").strip()
        model = str(data.get("model") or "").strip()
        disabled = bool(data.get("disabled"))
        if not provider or not model:
            return _json({"error": "Provide both provider and model."}, 400)
        try:
            router.set_disabled(provider, model, disabled)
        except ValueError as exc:
            return _json({"error": str(exc)}, 400)
        log.info("Web panel %s model %s:%s", "disabled" if disabled else "enabled", provider, model)
        return _json({"ok": True, "disabled": disabled})

    async def _reset_model(self, request: web.Request) -> web.Response:
        router = getattr(self.bot, "router", None)
        if router is None:
            return _json({"error": "The AI router is not ready."}, 503)
        data = await self._body(request)
        provider = str(data.get("provider") or "").strip()
        model = str(data.get("model") or "").strip()
        if not provider or not model:
            return _json({"error": "Provide both provider and model."}, 400)
        try:
            router.reset(provider, model)
        except ValueError as exc:
            return _json({"error": str(exc)}, 400)
        log.info("Web panel reset model %s:%s", provider, model)
        return _json({"ok": True})

    async def _update_guild(self, request: web.Request) -> web.Response:
        guild_id = _safe_int(request.match_info.get("guild_id"), 0)
        guild = next(
            (g for g in self._guilds_list() if _safe_int(getattr(g, "id", 0)) == guild_id),
            None,
        )
        if guild is None:
            return _json({"error": "Unknown guild."}, 404)
        db = getattr(self.bot, "db", None)
        if db is None:
            return _json({"error": "The data store is not ready."}, 503)
        data = await self._body(request)

        if "auto_action_without_wake" in data:
            db.set_config(guild_id, "auto_action_without_wake", bool(data["auto_action_without_wake"]))

        if "session_seconds" in data:
            seconds = _safe_int(data.get("session_seconds"), 0)
            if not 30 <= seconds <= 86400:
                return _json({"error": "Session seconds must be between 30 and 86400."}, 400)
            db.set_config(guild_id, "session_seconds", seconds)

        for field, key, label in (
            ("log_channel_id", "log_channel_id", "log channel"),
            ("approval_channel_id", "approval_channel_id", "approval channel"),
        ):
            if field not in data:
                continue
            channel_id = _safe_int(data.get(field), 0)
            if channel_id:
                channel = guild.get_channel(channel_id)
                if channel is None:
                    return _json({"error": f"That {label} does not exist in this server."}, 400)
                if _channel_type(channel) not in {"text", "news"}:
                    return _json({"error": f"The {label} must be a text channel."}, 400)
            db.set_config(guild_id, key, channel_id)
            if field == "log_channel_id":
                logging_config = dict(db.get_config(guild_id, "logging", {}) or {})
                logging_config["channel_id"] = channel_id
                db.set_config(guild_id, "logging", logging_config)

        for field, key, label in (
            ("mod_role_id", "mod_role_id", "moderator role"),
            ("admin_role_id", "admin_role_id", "admin role"),
        ):
            if field not in data:
                continue
            role_id = _safe_int(data.get(field), 0)
            if role_id and guild.get_role(role_id) is None:
                return _json({"error": f"That {label} does not exist in this server."}, 400)
            db.set_config(guild_id, key, role_id)

        if "game_category_id" in data:
            category_id = _safe_int(data.get("game_category_id"), 0)
            if category_id:
                category = guild.get_channel(category_id)
                if category is None:
                    return _json({"error": "That category does not exist in this server."}, 400)
                if _channel_type(category) != "category":
                    return _json({"error": "The game channel must be a category."}, 400)
            db.set_config(guild_id, "game_category_id", category_id)

        log.info("Web panel updated settings for guild %s", guild_id)
        return _json({"ok": True, "guild": self._guild_row(guild)})
