"""Local Jarvis control room web server.

The control room is deliberately dependency-free: aiohttp serves one HTML page
plus JSON endpoints, and the page draws its own charts with inline SVG.  Nothing
is loaded from a CDN, so it also works on an air-gapped machine.

Security defaults:

* bind to ``127.0.0.1`` only;
* if ``JARVIS_WEB_TOKEN`` is set, every request needs it (browser cookie or
  ``Authorization: Bearer``);
* exposing the panel on a non-loopback address without a token is refused;
* mutating requests must carry ``X-Requested-With: jarvis-web``, which blocks
  simple cross-site form posts;
* API keys and the Discord token are never returned by any endpoint.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import time
from pathlib import Path
from typing import Any

from aiohttp import web

from ..ai.prompt import PERSONA
from ..logging_setup import recent_logs
from ..runtime import AI_FIELDS, coerce_ai_value
from ..util import utcnow
from ..version import VERSION_NAME, __version__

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
                "Refusing to expose the control room on "
                f"{self.host} without JARVIS_WEB_TOKEN. Set a token or bind to 127.0.0.1."
            )

        app = web.Application(middlewares=[self._middleware])
        app.router.add_get("/", self._index)
        app.router.add_get("/api/health", self._health)
        app.router.add_get("/api/summary", self._summary)
        app.router.add_get("/api/profile", self._profile_get)
        app.router.add_post("/api/profile", self._profile_update)
        app.router.add_post("/api/presence", self._presence_update)
        app.router.add_get("/api/models", self._models)
        app.router.add_post("/api/models/select", self._select_model)
        app.router.add_post("/api/models/state", self._model_state)
        app.router.add_post("/api/models/reset", self._reset_model)
        app.router.add_post("/api/models/reset-all", self._reset_all_models)
        app.router.add_get("/api/usage", self._usage)
        app.router.add_get("/api/guilds", self._guilds)
        app.router.add_post("/api/guilds/{guild_id}", self._update_guild)
        app.router.add_get("/api/settings", self._settings_get)
        app.router.add_post("/api/settings", self._settings_update)
        app.router.add_get("/api/updates", self._updates_status)
        app.router.add_post("/api/updates/check", self._updates_check)
        app.router.add_post("/api/updates/apply", self._updates_apply)
        app.router.add_post("/api/updates/skip", self._updates_skip)
        app.router.add_get("/api/logs", self._logs)
        self.app = app

        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, self.host, self.port)
        await self.site.start()
        shown = "127.0.0.1" if self.host in {"0.0.0.0", "::", ""} else self.host
        self.url = f"http://{shown}:{self.port}"
        log.info(
            "Website online at %s — %s control room is ready%s",
            self.url,
            VERSION_NAME,
            " (token required)" if self.token else "",
        )

    async def stop(self) -> None:
        if self.runner is not None:
            await self.runner.cleanup()
            self.runner = None
            self.site = None
            self.app = None
            log.info("Control room website is offline")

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
                    return _json({"error": "Unauthorized. Provide the control room token."}, 401)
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
<title>Jarvis 3.5 · Control room sign in</title>
<style>
  :root { color-scheme: dark; }
  body { margin:0; min-height:100vh; display:grid; place-items:center;
         font:15px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;
         background:radial-gradient(700px 420px at 50% 0%, #1b1840, #090b11 70%); color:#e7eaf3; }
  form { width:min(380px,90vw); padding:28px; border-radius:16px;
         background:#111521; border:1px solid #242a3b; box-shadow:0 18px 50px #0008; }
  .mark { width:46px; height:46px; border-radius:13px; display:grid; place-items:center; font-size:23px;
          background:linear-gradient(145deg,#7c6cff,#4133af); margin-bottom:14px; }
  h1 { margin:0 0 6px; font-size:20px; }
  p { margin:0 0 18px; color:#8f98ad; font-size:13px; }
  input { width:100%; box-sizing:border-box; padding:11px 13px; border-radius:9px;
          border:1px solid #2c3348; background:#0b0d14; color:#e7eaf3; font:inherit; }
  button { width:100%; margin-top:12px; padding:11px; border:0; border-radius:9px;
           background:#6d5dfc; color:#fff; font:600 14px inherit; cursor:pointer; }
  button:hover { filter:brightness(1.08); }
</style></head><body>
<form method="get" action="/">
  <div class="mark">🤵</div>
  <h1>Jarvis control room</h1>
  <p>Enter the token from <code>JARVIS_WEB_TOKEN</code> to unlock full control.</p>
  <input name="token" type="password" autofocus autocomplete="current-password" placeholder="Control room token">
  <button type="submit">Unlock control room</button>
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
        updater = getattr(self.bot, "updater", None)
        current = updater.current_version() if updater is not None else __version__
        return _json(
            {
                "ok": True,
                "website": "online",
                "version": current,
                "uptime": round(time.time() - self.started_at, 1),
                "bot": self._bot_name(),
            }
        )

    # -- helpers -----------------------------------------------------------
    def _bot_name(self) -> str:
        user = getattr(self.bot, "user", None)
        return str(getattr(user, "display_name", "") or getattr(user, "name", "") or "Jarvis")

    def _bot_id(self) -> str:
        user = getattr(self.bot, "user", None)
        return str(getattr(user, "id", "") or "")

    def _guilds_list(self) -> list[Any]:
        return list(getattr(self.bot, "guilds", []) or [])

    def _profile_payload(self) -> dict[str, Any]:
        bot = self.bot
        if hasattr(bot, "profile_dict"):
            try:
                return bot.profile_dict()
            except Exception:
                log.debug("Profile snapshot failed", exc_info=True)
        return {
            "id": self._bot_id(),
            "username": self._bot_name(),
            "display_name": self._bot_name(),
            "avatar_url": None,
            "banner_url": None,
            "bio": str(bot.runtime.get("profile.bio", "") or "") if hasattr(bot, "runtime") else "",
        }

    def _presence_payload(self) -> dict[str, Any]:
        runtime = getattr(self.bot, "runtime", None)
        saved = runtime.get("presence", {}) if runtime is not None else {}
        live_status = getattr(getattr(self.bot, "status", None), "name", None)
        activity = getattr(self.bot, "activity", None)
        live_activity = ""
        if activity is not None:
            kind = getattr(getattr(activity, "type", None), "name", "activity")
            name = getattr(activity, "name", "") or ""
            live_activity = f"{kind} {name}".strip()
        if not live_status:
            live_status = saved.get("status", "online")
        live_status = str(live_status).lower()
        return {
            "saved": saved,
            "live_status": live_status,
            "live_activity": live_activity,
        }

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

    def _effective_ai(self) -> dict[str, Any]:
        settings = self.settings
        return {
            key: getattr(settings, attr, None)
            for key, (attr, _kind, _low, _high) in AI_FIELDS.items()
        }

    def _default_ai(self) -> dict[str, Any]:
        defaults = getattr(self.bot, "_default_ai_settings", None)
        if isinstance(defaults, dict) and defaults:
            return {key: defaults.get(key) for key in AI_FIELDS}
        return self._effective_ai()

    def _settings_payload(self) -> dict[str, Any]:
        runtime = self.bot.runtime
        updater = getattr(self.bot, "updater", None)
        return {
            "version": updater.current_version() if updater is not None else __version__,
            "prompt": {
                "system_prompt": str(runtime.get("prompt.system_prompt", "") or ""),
                "default_persona": PERSONA,
            },
            "ai": {
                "effective": self._effective_ai(),
                "defaults": self._default_ai(),
                "overrides": runtime.get("ai", {}) or {},
                "fields": [
                    {
                        "key": key,
                        "type": kind.__name__,
                        "min": low,
                        "max": high,
                        "env_default": self._default_ai().get(key),
                    }
                    for key, (_attr, kind, low, high) in AI_FIELDS.items()
                ],
            },
            "updates": {
                "auto_check": bool(updater.auto_check()) if updater is not None else False,
                "interval_hours": updater.interval_seconds() / 3600.0 if updater is not None else 6.0,
                "repo": updater.repo if updater is not None else "",
                "branch": updater.branch if updater is not None else "",
            },
        }

    # -- data --------------------------------------------------------------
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
        updater = getattr(bot, "updater", None)
        update_status = updater.status() if updater is not None else None
        web_url = getattr(self, "url", f"http://{self.host}:{self.port}")
        return _json(
            {
                "version": updater.current_version() if updater is not None else __version__,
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
                "profile": self._profile_payload(),
                "presence": self._presence_payload(),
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
                "update": {
                    "current": update_status["current"],
                    "latest": update_status["latest"],
                    "available": update_status["available"],
                    "skipped_current": update_status["skipped_current"],
                    "release_url": update_status["release_url"],
                    "last_error": update_status["last_error"],
                }
                if update_status
                else None,
                "web": {
                    "host": self.host,
                    "port": self.port,
                    "auth": bool(self.token),
                    "url": web_url,
                    "online": True,
                },
            }
        )

    async def _profile_get(self, request: web.Request) -> web.Response:
        return _json({"profile": self._profile_payload(), "presence": self._presence_payload()})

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

    async def _settings_get(self, request: web.Request) -> web.Response:
        return _json(self._settings_payload())

    async def _updates_status(self, request: web.Request) -> web.Response:
        updater = getattr(self.bot, "updater", None)
        if updater is None:
            return _json({"error": "The updater is not available."}, 503)
        return _json(updater.status())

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

    async def _profile_update(self, request: web.Request) -> web.Response:
        data = await self._body(request)
        try:
            result = await self.bot.update_profile(data)
        except ValueError as exc:
            return _json({"error": str(exc)}, 400)
        except RuntimeError as exc:
            return _json({"error": str(exc)}, 502)
        except Exception as exc:
            log.exception("Profile update failed")
            return _json({"error": f"Could not update the profile: {exc}"}, 500)
        return _json(result)

    async def _presence_update(self, request: web.Request) -> web.Response:
        data = await self._body(request)
        try:
            presence = await self.bot.apply_presence(data, persist=True, log_change=True)
        except ValueError as exc:
            return _json({"error": str(exc)}, 400)
        except RuntimeError as exc:
            return _json({"error": str(exc)}, 502)
        except Exception as exc:
            log.exception("Presence update failed")
            return _json({"error": f"Could not update presence: {exc}"}, 500)
        return _json({"ok": True, "presence": presence, "live": self._presence_payload()})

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
        self.bot.runtime.set("model.pinned", {"provider": target.provider, "model": target.model})
        log.info("Control room pinned model %s", target.label)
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
        log.info("Control room %s model %s:%s", "disabled" if disabled else "enabled", provider, model)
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
        log.info("Control room reset model %s:%s", provider, model)
        return _json({"ok": True})

    async def _reset_all_models(self, request: web.Request) -> web.Response:
        router = getattr(self.bot, "router", None)
        if router is None:
            return _json({"error": "The AI router is not ready."}, 503)
        count = router.reset_all()
        log.info("Control room reset all model health")
        return _json({"ok": True, "models": count})

    async def _settings_update(self, request: web.Request) -> web.Response:
        data = await self._body(request)
        runtime = self.bot.runtime
        settings = self.bot.settings
        defaults = self._default_ai()

        prompt_text: str | None = None
        reset_prompt = bool(data.get("reset_prompt"))
        if not reset_prompt and "system_prompt" in data:
            prompt_text = str(data.get("system_prompt") or "").strip()
            if len(prompt_text) > 12000:
                return _json({"error": "The default prompt must be 12,000 characters or fewer."}, 400)

        reset_ai = bool(data.get("reset_ai"))
        ai_updates: dict[str, Any] = {}
        ai_removals: list[str] = []
        if not reset_ai and isinstance(data.get("ai"), dict):
            for key, value in data["ai"].items():
                if key not in AI_FIELDS:
                    return _json({"error": f"Unknown AI setting: {key}"}, 400)
                if value is None or value == "":
                    ai_removals.append(key)
                    continue
                try:
                    ai_updates[key] = coerce_ai_value(key, value)
                except ValueError as exc:
                    return _json({"error": str(exc)}, 400)

        auto_check: bool | None = None
        if isinstance(data.get("updates"), dict) and "auto_check" in data["updates"]:
            auto_check = bool(data["updates"]["auto_check"])

        # Validation passed; apply changes.
        if reset_prompt:
            runtime.set("prompt.system_prompt", "")
            log.info("Control room reset the default prompt to the built-in persona")
        elif prompt_text is not None:
            runtime.set("prompt.system_prompt", prompt_text)
            log.info(
                "Control room %s the default prompt",
                "updated" if prompt_text else "cleared",
            )

        if reset_ai:
            for key, (attr, _kind, _low, _high) in AI_FIELDS.items():
                setattr(settings, attr, defaults.get(key, getattr(settings, attr, None)))
            runtime.set("ai", {})
            log.info("Control room restored AI settings to environment defaults")
        elif ai_updates or ai_removals:
            overrides = dict(runtime.get("ai", {}) or {})
            for key in ai_removals:
                overrides.pop(key, None)
                attr = AI_FIELDS[key][0]
                setattr(settings, attr, defaults.get(key, getattr(settings, attr, None)))
            for key, value in ai_updates.items():
                overrides[key] = value
                setattr(settings, AI_FIELDS[key][0], value)
            runtime.set("ai", overrides)
            log.info("Control room updated AI settings: %s", ", ".join(sorted(set(ai_updates) | set(ai_removals))))

        if auto_check is not None:
            updater = getattr(self.bot, "updater", None)
            if updater is not None:
                updater.set_auto_check(auto_check)

        return _json({"ok": True, "settings": self._settings_payload()})

    async def _updates_check(self, request: web.Request) -> web.Response:
        updater = getattr(self.bot, "updater", None)
        if updater is None:
            return _json({"error": "The updater is not available."}, 503)
        status = await updater.check(force=True)
        return _json(status)

    async def _updates_apply(self, request: web.Request) -> web.Response:
        updater = getattr(self.bot, "updater", None)
        if updater is None:
            return _json({"error": "The updater is not available."}, 503)
        if updater.status().get("busy"):
            return _json({"error": "An update is already in progress."}, 409)
        status = await updater.check(force=True)
        if not status.get("available"):
            return _json({"error": status.get("last_error") or "Jarvis is already up to date."}, 400)
        if updater.status().get("busy"):
            return _json({"error": "An update is already in progress."}, 409)
        log.info("Control room requested update to Jarvis v%s", status["latest"])
        asyncio.create_task(updater.apply_and_restart())
        return _json(
            {
                "ok": True,
                "message": f"Updating to Jarvis v{status['latest']}. The bot will restart when the download finishes.",
                "latest": status["latest"],
            }
        )

    async def _updates_skip(self, request: web.Request) -> web.Response:
        updater = getattr(self.bot, "updater", None)
        if updater is None:
            return _json({"error": "The updater is not available."}, 503)
        status = await updater.skip()
        return _json(status)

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

        log.info("Control room updated settings for guild %s", guild_id)
        return _json({"ok": True, "guild": self._guild_row(guild)})
