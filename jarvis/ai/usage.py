"""Token and request accounting for the AI router.

The web panel needs to answer questions like "how many Gemini tokens did we
use in the last day?" without asking the provider.  This module keeps a small,
crash-tolerant aggregate in memory and mirrors it to a JSON file so the graphs
survive a restart.

Only aggregates are stored: one row per model per 15-minute slot plus lifetime
totals and the last few hundred requests.  Nothing here contains message
content, so the file is safe to keep next to the bot.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

SLOT = 15 * 60
SLOTS_PER_HOUR = 4
RETENTION_HOURS = 24 * 14
MAX_RECENT = 250
SAVE_EVERY = 25


@dataclass
class Bucket:
    """Aggregated counters for one model in one time window."""

    requests: int = 0
    ok: int = 0
    errors: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    latency_ms: float = 0.0
    last_used: float = 0.0

    def add(self, other: "Bucket") -> None:
        self.requests += other.requests
        self.ok += other.ok
        self.errors += other.errors
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.total_tokens += other.total_tokens
        self.latency_ms += other.latency_ms
        self.last_used = max(self.last_used, other.last_used)

    @property
    def avg_latency_ms(self) -> float:
        return round(self.latency_ms / self.requests, 1) if self.requests else 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "requests": self.requests,
            "ok": self.ok,
            "errors": self.errors,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "latency_ms": round(self.latency_ms, 1),
            "avg_latency_ms": self.avg_latency_ms,
            "last_used": self.last_used,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Bucket":
        return cls(
            requests=int(data.get("requests", 0) or 0),
            ok=int(data.get("ok", 0) or 0),
            errors=int(data.get("errors", 0) or 0),
            prompt_tokens=int(data.get("prompt_tokens", 0) or 0),
            completion_tokens=int(data.get("completion_tokens", 0) or 0),
            total_tokens=int(data.get("total_tokens", 0) or 0),
            latency_ms=float(data.get("latency_ms", 0.0) or 0.0),
            last_used=float(data.get("last_used", 0.0) or 0.0),
        )


class UsageTracker:
    """Records per-model usage and serves chart-ready snapshots."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path).expanduser() if path else None
        self._lock = threading.RLock()
        self._totals: dict[str, Bucket] = {}
        self._slots: dict[int, dict[str, Bucket]] = {}
        self._recent: list[dict[str, Any]] = []
        self._dirty = 0
        self._last_save = 0.0
        self._started = time.time()
        self._load()

    # -- persistence -------------------------------------------------------
    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log.warning("Could not read usage history from %s", self.path)
            return
        if not isinstance(raw, dict):
            return
        for label, data in (raw.get("totals") or {}).items():
            if isinstance(data, dict):
                self._totals[str(label)] = Bucket.from_dict(data)
        for slot, models in (raw.get("slots") or {}).items():
            try:
                key = int(slot)
            except (TypeError, ValueError):
                continue
            if not isinstance(models, dict):
                continue
            bucket_map: dict[str, Bucket] = {}
            for label, data in models.items():
                if isinstance(data, dict):
                    bucket_map[str(label)] = Bucket.from_dict(data)
            if bucket_map:
                self._slots[key] = bucket_map
        recent = raw.get("recent")
        if isinstance(recent, list):
            self._recent = [row for row in recent if isinstance(row, dict)][-MAX_RECENT:]
        self._prune()

    def save(self) -> None:
        if self.path is None:
            return
        with self._lock:
            payload = {
                "version": 2,
                "totals": {label: b.as_dict() for label, b in self._totals.items()},
                "slots": {
                    str(slot): {label: b.as_dict() for label, b in models.items()}
                    for slot, models in self._slots.items()
                },
                "recent": self._recent[-MAX_RECENT:],
            }
            self._dirty = 0
            self._last_save = time.time()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            log.warning("Could not save usage history to %s", self.path, exc_info=True)

    def _maybe_save(self) -> None:
        if self._dirty >= SAVE_EVERY or (time.time() - self._last_save) > 60:
            self.save()

    def _prune(self) -> None:
        cutoff = int(time.time() // SLOT) - RETENTION_HOURS * SLOTS_PER_HOUR
        for slot in [key for key in self._slots if key < cutoff]:
            del self._slots[slot]

    # -- recording ---------------------------------------------------------
    def record(
        self,
        *,
        provider: str,
        model: str,
        ok: bool,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int = 0,
        latency_ms: float = 0.0,
        error: str = "",
    ) -> None:
        label = f"{provider}:{model}" if provider and model else (model or provider or "unknown")
        now = time.time()
        slot = int(now // SLOT)
        prompt_tokens = max(0, int(prompt_tokens or 0))
        completion_tokens = max(0, int(completion_tokens or 0))
        if not total_tokens:
            total_tokens = prompt_tokens + completion_tokens

        bucket = Bucket(
            requests=1,
            ok=1 if ok else 0,
            errors=0 if ok else 1,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=max(0, int(total_tokens or 0)),
            latency_ms=max(0.0, float(latency_ms or 0.0)),
            last_used=now,
        )
        with self._lock:
            self._totals.setdefault(label, Bucket()).add(bucket)
            self._slots.setdefault(slot, {}).setdefault(label, Bucket()).add(bucket)
            self._recent.append(
                {
                    "at": now,
                    "label": label,
                    "provider": provider,
                    "model": model,
                    "ok": bool(ok),
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": max(0, int(total_tokens or 0)),
                    "latency_ms": round(max(0.0, float(latency_ms or 0.0)), 1),
                    "error": str(error or "")[:300],
                }
            )
            if len(self._recent) > MAX_RECENT:
                self._recent = self._recent[-MAX_RECENT:]
            self._dirty += 1
            self._prune()
            self._maybe_save()

    # -- reporting ---------------------------------------------------------
    def snapshot(self, hours: int = 24, *, bucket_minutes: int = 60) -> dict[str, Any]:
        """Return totals and a time series suitable for a chart."""
        hours = max(1, min(RETENTION_HOURS, int(hours or 24)))
        bucket_minutes = max(15, min(360, int(bucket_minutes or 60)))
        bucket_minutes = max(15, (bucket_minutes // 15) * 15)
        width = bucket_minutes * 60
        now = time.time()
        start = now - hours * 3600
        start_aligned = (int(start // width)) * width
        bucket_count = max(1, int((now - start_aligned) // width) + 1)

        with self._lock:
            labels = sorted(self._totals)
            series = [
                {
                    "at": start_aligned + i * width,
                    "requests": 0,
                    "errors": 0,
                    "total_tokens": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "models": {},
                }
                for i in range(bucket_count)
            ]
            for slot, models in self._slots.items():
                slot_start = slot * SLOT
                if slot_start < start_aligned or slot_start > now:
                    continue
                index = int((slot_start - start_aligned) // width)
                if index < 0 or index >= len(series):
                    continue
                row = series[index]
                for label, bucket in models.items():
                    row["requests"] += bucket.requests
                    row["errors"] += bucket.errors
                    row["total_tokens"] += bucket.total_tokens
                    row["prompt_tokens"] += bucket.prompt_tokens
                    row["completion_tokens"] += bucket.completion_tokens
                    model_row = row["models"].setdefault(
                        label, {"requests": 0, "total_tokens": 0}
                    )
                    model_row["requests"] += bucket.requests
                    model_row["total_tokens"] += bucket.total_tokens

            totals = []
            for label in labels:
                bucket = self._totals[label]
                provider, _, model = label.partition(":")
                totals.append(
                    {
                        "label": label,
                        "provider": provider,
                        "model": model or label,
                        **bucket.as_dict(),
                    }
                )
            totals.sort(key=lambda row: row["total_tokens"], reverse=True)
            recent = list(reversed(self._recent[-60:]))
            lifetime = {
                "requests": sum(b.requests for b in self._totals.values()),
                "tokens": sum(b.total_tokens for b in self._totals.values()),
                "errors": sum(b.errors for b in self._totals.values()),
                "models": len(labels),
            }
            window = {
                "requests": sum(row["requests"] for row in series),
                "tokens": sum(row["total_tokens"] for row in series),
                "errors": sum(row["errors"] for row in series),
            }
            started = self._started

        return {
            "hours": hours,
            "bucket_minutes": bucket_minutes,
            "started_at": started,
            "totals": totals,
            "series": series,
            "recent": recent,
            "summary": lifetime,
            "window": window,
        }

    def close(self) -> None:
        try:
            self.save()
        except Exception:
            log.debug("Usage history save failed", exc_info=True)
