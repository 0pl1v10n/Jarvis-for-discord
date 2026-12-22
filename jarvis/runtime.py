"""Small local runtime state for the control room.

Environment variables remain the deployment defaults.  This file holds only
changes made live from the control room: public bio, presence, custom default
prompt, AI overrides, the pinned model, and update-check metadata.  It never
stores provider keys, the Discord token, or message content.

The file is written atomically and is ignored by git.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import threading
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

PRESENCE_STATUSES = ("online", "idle", "dnd", "invisible")
ACTIVITY_TYPES = ("listening", "playing", "watching", "competing", "streaming", "none")

DEFAULT_PRESENCE = {
    "status": "online",
    "activity_type": "listening",
    "activity_text": "“Jarvis” — at your service",
    "stream_url": "",
}

DEFAULTS: dict[str, Any] = {
    "profile": {"bio": ""},
    "presence": dict(DEFAULT_PRESENCE),
    "prompt": {"system_prompt": ""},
    "ai": {},
    "model": {"pinned": None},
    "updates": {
        "auto_check": None,
        "skipped_version": "",
        "latest_version": "",
        "latest_url": "",
        "latest_notes": "",
        "published_at": "",
        "checked_at": 0,
        "last_error": "",
        "last_applied_version": "",
        "last_applied_at": 0,
        "last_apply_error": "",
    },
}

# API/runtime key -> (Settings attribute, python type, minimum, maximum)
AI_FIELDS: dict[str, tuple[str, type, float | int | None, float | int | None]] = {
    "temperature": ("ai_temperature", float, 0.0, 2.0),
    "max_output_tokens": ("ai_max_output_tokens", int, 64, 32768),
    "max_tool_rounds": ("ai_max_tool_rounds", int, 1, 20),
    "history_messages": ("ai_history_messages", int, 2, 200),
    "history_chars": ("ai_history_chars", int, 1000, 200000),
    "cooldown_seconds": ("cooldown_seconds", float, 0.0, 60.0),
    "session_seconds": ("session_seconds", int, 30, 86400),
    "auto_action_without_wake": ("auto_action_without_wake", bool, None, None),
}


def _deep_merge(base: dict[str, Any], value: Any) -> dict[str, Any]:
    result = copy.deepcopy(base)
    if not isinstance(value, dict):
        return result
    for key, item in value.items():
        if key in result and isinstance(result[key], dict):
            result[key] = _deep_merge(result[key], item)
        elif key in result:
            result[key] = copy.deepcopy(item)
    return result


def coerce_ai_value(key: str, value: Any) -> Any:
    """Validate and coerce one AI override value."""
    if key not in AI_FIELDS:
        raise ValueError(f"Unknown AI setting: {key}")
    _attr, kind, low, high = AI_FIELDS[key]
    if kind is bool:
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in {"1", "true", "yes", "on"}:
            return True
        if text in {"0", "false", "no", "off"}:
            return False
        raise ValueError(f"{key} must be true or false.")
    try:
        coerced = kind(value)
    except (TypeError, ValueError):
        raise ValueError(f"{key} must be a {'whole number' if kind is int else 'number'}.") from None
    if low is not None and coerced < low:
        raise ValueError(f"{key} must be at least {low}.")
    if high is not None and coerced > high:
        raise ValueError(f"{key} must be at most {high}.")
    return coerced


def coerce_presence(payload: dict[str, Any], current: dict[str, Any] | None = None) -> dict[str, Any]:
    base = dict(DEFAULT_PRESENCE)
    if current:
        base.update({key: current[key] for key in DEFAULT_PRESENCE if key in current})
    data = dict(base)
    for key in DEFAULT_PRESENCE:
        if key in payload:
            data[key] = str(payload[key] if payload[key] is not None else "").strip()
    status = data["status"].lower()
    if status == "offline":
        status = "invisible"
    if status not in PRESENCE_STATUSES:
        raise ValueError("Status must be online, idle, dnd, or invisible.")
    activity_type = data["activity_type"].lower() or "none"
    if activity_type not in ACTIVITY_TYPES:
        raise ValueError("Activity type must be playing, watching, listening, competing, streaming, or none.")
    activity_text = data["activity_text"][:128]
    stream_url = data["stream_url"][:256]
    if activity_type == "streaming":
        if not activity_text:
            raise ValueError("Streaming needs an activity title.")
        if not stream_url.startswith(("https://", "http://")):
            raise ValueError("Streaming needs a valid http(s) stream URL (for example a Twitch or YouTube link).")
    if activity_type == "none":
        activity_text = ""
        stream_url = ""
    elif not activity_text:
        raise ValueError("Add an activity text, or choose activity type 'none'.")
    return {
        "status": status,
        "activity_type": activity_type,
        "activity_text": activity_text,
        "stream_url": stream_url if activity_type == "streaming" else "",
    }


def apply_runtime_settings(settings: Any, runtime: "RuntimeState") -> dict[str, Any]:
    """Apply saved AI overrides to a live Settings object."""
    applied: dict[str, Any] = {}
    raw = runtime.get("ai", {}) or {}
    if not isinstance(raw, dict):
        return applied
    for key, value in raw.items():
        if key not in AI_FIELDS:
            continue
        try:
            coerced = coerce_ai_value(key, value)
        except ValueError:
            continue
        setattr(settings, AI_FIELDS[key][0], coerced)
        applied[key] = coerced
    return applied


class RuntimeState:
    """Thread-safe JSON state with nested defaults and atomic saves."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._data: dict[str, Any] = copy.deepcopy(DEFAULTS)
        self.load()

    def load(self) -> None:
        with self._lock:
            if not self.path.exists():
                self._data = copy.deepcopy(DEFAULTS)
                return
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                log.warning("Could not read runtime state %s: %s", self.path, exc)
                self._data = copy.deepcopy(DEFAULTS)
                return
            self._data = _deep_merge(DEFAULTS, raw)

    def save(self) -> None:
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_name(self.path.name + ".tmp")
                tmp.write_text(json.dumps(self._data, indent=2, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, self.path)
            except OSError:
                log.exception("Could not save runtime state to %s", self.path)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data)

    def get(self, path: str, default: Any = None) -> Any:
        with self._lock:
            node: Any = self._data
            for part in path.split("."):
                if not isinstance(node, dict) or part not in node:
                    return default
                node = node[part]
            return copy.deepcopy(node)

    def set(self, path: str, value: Any, *, save: bool = True) -> Any:
        with self._lock:
            parts = path.split(".")
            node = self._data
            for part in parts[:-1]:
                if not isinstance(node.get(part), dict):
                    node[part] = {}
                node = node[part]
            node[parts[-1]] = copy.deepcopy(value)
            if save:
                self.save()
            return copy.deepcopy(value)

    def update_section(self, section: str, values: dict[str, Any], *, save: bool = True) -> dict[str, Any]:
        with self._lock:
            current = self._data.get(section)
            if not isinstance(current, dict):
                current = {}
                self._data[section] = current
            current.update(copy.deepcopy(values))
            if save:
                self.save()
            return copy.deepcopy(current)
