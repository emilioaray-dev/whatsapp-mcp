"""Persistent scheduled WhatsApp messages backed by SurrealDB 4.x.

Stores scheduled messages in SurrealDB (`personal/whatsapp`, table `scheduled_message`)
using the same /signin JWT + Bearer /sql pattern as `surreal_cache.py`.

Design invariants:
- IANA timezone required (zoneinfo) for DST-safe scheduling.
- Fail-closed send window (`not_after`): messages missed during downtime are marked
  `expired` and never dispatched outside their window.
- At-most-once delivery: atomic claim (`pending` -> `sending`) before calling the bridge
  and no automatic retries on `POST /api/send`.
- Background dispatcher runs ONLY when `WA_SCHEDULER_ENABLED=true` (in-cluster pod).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests

logger = logging.getLogger("whatsapp_scheduler")

TIMEOUT = (3, 10)
VALID_STATUSES = frozenset({"pending", "sending", "sent", "cancelled", "expired", "failed"})
_SCHEDULE_ID_RE = re.compile(r"^sm_[a-f0-9]{16,32}$")
MAX_MESSAGE_LENGTH = 4096
DEFAULT_WINDOW_SECONDS = 3600
DEFAULT_MAX_PENDING = 10


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso_in_tz(value: str, tz: ZoneInfo) -> datetime:
    raw = (value or "").strip()
    if not raw:
        raise ValueError("datetime value is required")
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def _make_schedule_id(idempotency_key: Optional[str]) -> str:
    if idempotency_key and idempotency_key.strip():
        digest = hashlib.sha256(idempotency_key.strip().encode("utf-8")).hexdigest()[:24]
        return f"sm_{digest}"
    return f"sm_{secrets.token_hex(12)}"


def _validate_schedule_id(schedule_id: str) -> str:
    sid = (schedule_id or "").strip()
    if not _SCHEDULE_ID_RE.match(sid):
        raise ValueError("invalid schedule_id format")
    return sid


def _normalize_row(row: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(row)
    # Strip SurrealDB internal record id if schedule_id is present
    if "schedule_id" not in out and isinstance(out.get("id"), str):
        out["schedule_id"] = out["id"].split(":", 1)[-1]
    out.pop("id", None)
    return out


class SurrealScheduleStore:
    """SurrealDB 4.x store for scheduled WhatsApp messages."""

    def __init__(
        self,
        url: str,
        user: str,
        password: str,
        ns: str = "personal",
        db: str = "whatsapp",
        max_pending: int = DEFAULT_MAX_PENDING,
    ):
        self.url = url.rstrip("/")
        self.user = user
        self.password = password
        self.ns = ns
        self.db = db
        self.max_pending = max_pending
        self._token: Optional[str] = None
        self._lock = threading.Lock()

    def _signin(self) -> Optional[str]:
        try:
            resp = requests.post(
                f"{self.url}/signin",
                json={"NS": self.ns, "DB": self.db, "user": self.user, "pass": self.password},
                headers={"Accept": "application/json", "Content-Type": "application/json"},
                timeout=TIMEOUT,
            )
            if resp.status_code != 200:
                return None
            tok = resp.json().get("token")
            if isinstance(tok, str) and tok:
                with self._lock:
                    self._token = tok
                return tok
            return None
        except Exception:
            return None

    def _sql(self, query: str) -> Tuple[bool, Any, Optional[str]]:
        with self._lock:
            token = self._token
        if not token:
            token = self._signin()
        if not token:
            return False, None, "SurrealDB authentication failed"

        for attempt in range(2):
            try:
                resp = requests.post(
                    f"{self.url}/sql",
                    data=query.encode("utf-8"),
                    headers={
                        "Accept": "application/json",
                        "Content-Type": "text/plain",
                        "Authorization": f"Bearer {token}",
                        "surreal-ns": self.ns,
                        "surreal-db": self.db,
                    },
                    timeout=TIMEOUT,
                )
                if resp.status_code == 401 and attempt == 0:
                    token = self._signin()
                    if not token:
                        return False, None, "SurrealDB re-authentication failed"
                    continue
                if resp.status_code != 200:
                    return False, None, f"SurrealDB HTTP {resp.status_code}"
                payload = resp.json()
                if not isinstance(payload, list) or not payload:
                    return False, None, "SurrealDB returned empty response"
                last = payload[-1]
                if last.get("status") != "OK":
                    return False, None, str(last.get("result") or "SurrealDB query error")
                return True, last.get("result"), None
            except requests.Timeout:
                return False, None, "SurrealDB request timed out"
            except Exception as exc:
                return False, None, f"SurrealDB error: {exc}"
        return False, None, "SurrealDB request failed"

    def get(self, schedule_id: str) -> Optional[Dict[str, Any]]:
        sid = _validate_schedule_id(schedule_id)
        ok, rows, _ = self._sql(f"SELECT * FROM scheduled_message:{sid};")
        if ok and isinstance(rows, list) and rows and isinstance(rows[0], dict):
            return _normalize_row(rows[0])
        return None

    def count_pending(self) -> int:
        ok, rows, _ = self._sql(
            "SELECT count() AS total FROM scheduled_message WHERE status = 'pending' GROUP ALL;"
        )
        if ok and isinstance(rows, list) and rows and isinstance(rows[0], dict):
            return int(rows[0].get("total", 0))
        return 0

    def schedule(
        self,
        recipient: str,
        message: str,
        send_at: str,
        tz_name: str,
        not_after: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        recipient = (recipient or "").strip()
        if not recipient:
            raise ValueError("recipient is required")
        if not message or not message.strip():
            raise ValueError("message is required")
        if len(message) > MAX_MESSAGE_LENGTH:
            raise ValueError(f"message exceeds maximum length of {MAX_MESSAGE_LENGTH} characters")

        tz_clean = (tz_name or "").strip()
        try:
            tz = ZoneInfo(tz_clean)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"invalid IANA timezone: {tz_name!r}") from None

        now_dt = (now or _now_utc()).astimezone(timezone.utc)
        now_epoch = int(now_dt.timestamp())

        send_local = _parse_iso_in_tz(send_at, tz)
        send_utc = send_local.astimezone(timezone.utc)
        send_epoch = int(send_utc.timestamp())

        if send_epoch < now_epoch - 30:
            raise ValueError("send_at must not be in the past")

        if not_after and not_after.strip():
            not_after_local = _parse_iso_in_tz(not_after, tz)
        else:
            not_after_local = (send_utc + timedelta(seconds=DEFAULT_WINDOW_SECONDS)).astimezone(tz)
        not_after_utc = not_after_local.astimezone(timezone.utc)
        not_after_epoch = int(not_after_utc.timestamp())

        if not_after_epoch <= send_epoch:
            raise ValueError("not_after must be after send_at")

        sid = _make_schedule_id(idempotency_key)

        if idempotency_key and idempotency_key.strip():
            existing = self.get(sid)
            if existing is not None:
                return {"success": True, "deduplicated": True, "scheduled": existing}

        pending = self.count_pending()
        if pending >= self.max_pending:
            raise ValueError(
                f"pending scheduled message limit reached ({self.max_pending}); cancel or wait for pending messages"
            )

        doc: Dict[str, Any] = {
            "schedule_id": sid,
            "recipient": recipient,
            "message": message,
            "timezone": tz_clean,
            "send_at_local": send_local.isoformat(),
            "send_at_utc": _iso_utc(send_utc),
            "send_at_epoch": send_epoch,
            "not_after_local": not_after_local.isoformat(),
            "not_after_utc": _iso_utc(not_after_utc),
            "not_after_epoch": not_after_epoch,
            "status": "pending",
            "idempotency_key": idempotency_key.strip() if idempotency_key and idempotency_key.strip() else None,
            "created_at": _iso_utc(now_dt),
            "claimed_at": None,
            "sent_at": None,
            "cancelled_at": None,
            "error": None,
            "dispatch_message": None,
        }
        ok, rows, err = self._sql(
            f"CREATE scheduled_message:{sid} CONTENT {json.dumps(doc, ensure_ascii=False)};"
        )
        if not ok:
            # Handle race on idempotency key
            if idempotency_key and idempotency_key.strip():
                existing = self.get(sid)
                if existing is not None:
                    return {"success": True, "deduplicated": True, "scheduled": existing}
            raise RuntimeError(err or "failed to persist scheduled message")

        saved = _normalize_row(rows[0]) if isinstance(rows, list) and rows else doc
        return {"success": True, "deduplicated": False, "scheduled": saved}

    def list_messages(
        self,
        status: Optional[str] = None,
        recipient: Optional[str] = None,
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        limit = max(1, min(int(limit or 20), 100))
        where = ""
        if status and status.strip():
            st = status.strip().lower()
            if st not in VALID_STATUSES:
                raise ValueError(f"invalid status: {status!r}; expected one of {sorted(VALID_STATUSES)}")
            where = f" WHERE status = '{st}'"

        ok, rows, err = self._sql(
            f"SELECT * FROM scheduled_message{where} ORDER BY send_at_epoch DESC LIMIT {limit};"
        )
        if not ok:
            raise RuntimeError(err or "failed to list scheduled messages")
        items = [_normalize_row(r) for r in (rows or []) if isinstance(r, dict)]
        if recipient and recipient.strip():
            needle = recipient.strip().lower()
            items = [item for item in items if needle in str(item.get("recipient", "")).lower()]
        return items

    def cancel(self, schedule_id: str, now: Optional[datetime] = None) -> Dict[str, Any]:
        sid = _validate_schedule_id(schedule_id)
        now_iso = _iso_utc(now or _now_utc())
        ok, rows, err = self._sql(
            f"UPDATE scheduled_message:{sid} SET status = 'cancelled', "
            f"cancelled_at = {json.dumps(now_iso)} WHERE status = 'pending' RETURN AFTER;"
        )
        if not ok:
            raise RuntimeError(err or "failed to cancel scheduled message")
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            return {"success": True, "scheduled": _normalize_row(rows[0])}

        existing = self.get(sid)
        if existing is None:
            return {"success": False, "message": f"scheduled message {sid} not found"}
        return {
            "success": False,
            "message": f"cannot cancel scheduled message {sid} in status '{existing.get('status')}'",
            "scheduled": existing,
        }

    # --- Dispatcher primitives ---

    def expire_stale(self, now_epoch: int) -> List[Dict[str, Any]]:
        ok, rows, _ = self._sql(
            f"UPDATE scheduled_message SET status = 'expired', "
            f"error = 'missed send window (past not_after)' "
            f"WHERE status = 'pending' AND not_after_epoch < {int(now_epoch)} RETURN AFTER;"
        )
        if ok and isinstance(rows, list):
            return [_normalize_row(r) for r in rows if isinstance(r, dict)]
        return []

    def next_due(self, now_epoch: int) -> Optional[Dict[str, Any]]:
        ok, rows, _ = self._sql(
            f"SELECT * FROM scheduled_message "
            f"WHERE status = 'pending' AND send_at_epoch <= {int(now_epoch)} "
            f"AND not_after_epoch >= {int(now_epoch)} "
            f"ORDER BY send_at_epoch ASC LIMIT 1;"
        )
        if ok and isinstance(rows, list) and rows and isinstance(rows[0], dict):
            return _normalize_row(rows[0])
        return None

    def claim(self, schedule_id: str, now_epoch: int, now_iso: str) -> Optional[Dict[str, Any]]:
        sid = _validate_schedule_id(schedule_id)
        ok, rows, _ = self._sql(
            f"UPDATE scheduled_message:{sid} SET status = 'sending', "
            f"claimed_at = {json.dumps(now_iso)} "
            f"WHERE status = 'pending' AND not_after_epoch >= {int(now_epoch)} RETURN AFTER;"
        )
        if ok and isinstance(rows, list) and rows and isinstance(rows[0], dict):
            return _normalize_row(rows[0])
        return None

    def mark_sent(self, schedule_id: str, now_iso: str, dispatch_message: str) -> None:
        sid = _validate_schedule_id(schedule_id)
        self._sql(
            f"UPDATE scheduled_message:{sid} SET status = 'sent', "
            f"sent_at = {json.dumps(now_iso)}, "
            f"dispatch_message = {json.dumps(dispatch_message, ensure_ascii=False)} RETURN NONE;"
        )

    def mark_failed(self, schedule_id: str, error: str) -> None:
        sid = _validate_schedule_id(schedule_id)
        self._sql(
            f"UPDATE scheduled_message:{sid} SET status = 'failed', "
            f"error = {json.dumps(error, ensure_ascii=False)} RETURN NONE;"
        )

    def mark_expired(self, schedule_id: str, reason: str) -> None:
        sid = _validate_schedule_id(schedule_id)
        self._sql(
            f"UPDATE scheduled_message:{sid} SET status = 'expired', "
            f"error = {json.dumps(reason, ensure_ascii=False)} RETURN NONE;"
        )


class ScheduledMessageDispatcher:
    """Background worker that dispatches due messages from SurrealDB at-most-once."""

    def __init__(
        self,
        store: SurrealScheduleStore,
        send_fn: Callable[[str, str], Tuple[bool, str]],
        poll_seconds: float = 10.0,
        jitter_min_seconds: float = 5.0,
        jitter_max_seconds: float = 25.0,
        min_gap_seconds: float = 60.0,
        sleep_fn: Callable[[float], None] = time.sleep,
        time_fn: Callable[[], float] = time.time,
    ):
        self.store = store
        self.send_fn = send_fn
        self.poll_seconds = max(1.0, float(poll_seconds))
        self.jitter_min = max(0.0, float(jitter_min_seconds))
        self.jitter_max = max(self.jitter_min, float(jitter_max_seconds))
        self.min_gap_seconds = max(0.0, float(min_gap_seconds))
        self._sleep = sleep_fn
        self._time = time_fn
        self._last_dispatch_ts: float = 0.0
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def run_once(self) -> Optional[str]:
        """Run one poll cycle. Returns the processed schedule_id (if any)."""
        now_ts = self._time()
        now_epoch = int(now_ts)
        now_iso = _iso_utc(datetime.fromtimestamp(now_ts, tz=timezone.utc))

        expired = self.store.expire_stale(now_epoch)
        for item in expired:
            logger.warning("Scheduled message %s expired (past not_after)", item.get("schedule_id"))

        if self._last_dispatch_ts > 0 and (now_ts - self._last_dispatch_ts) < self.min_gap_seconds:
            return None

        due = self.store.next_due(now_epoch)
        if not due:
            return None

        sid = str(due["schedule_id"])
        claimed = self.store.claim(sid, now_epoch, now_iso)
        if not claimed:
            return None

        # Bounded random jitter (never pushes past not_after_epoch)
        not_after_epoch = int(claimed.get("not_after_epoch", now_epoch))
        if self.jitter_max > 0:
            raw_jitter = random.uniform(self.jitter_min, self.jitter_max)
            remaining = max(0.0, float(not_after_epoch) - self._time() - 2.0)
            delay = min(raw_jitter, remaining)
            if delay > 0:
                self._sleep(delay)

        # Re-verify send window after jitter (fail-closed)
        post_ts = self._time()
        if int(post_ts) > not_after_epoch:
            self.store.mark_expired(sid, "missed send window after jitter")
            logger.warning("Scheduled message %s expired after jitter", sid)
            return sid

        # At-most-once dispatch (no retries)
        self._last_dispatch_ts = post_ts
        try:
            ok, msg = self.send_fn(str(claimed["recipient"]), str(claimed["message"]))
        except Exception as exc:
            self.store.mark_failed(sid, f"dispatch exception: {exc}")
            logger.error("Scheduled message %s failed with exception: %s", sid, exc)
            return sid

        done_iso = _iso_utc(datetime.fromtimestamp(self._time(), tz=timezone.utc))
        if ok:
            self.store.mark_sent(sid, done_iso, str(msg))
            logger.info("Scheduled message %s sent successfully", sid)
        else:
            self.store.mark_failed(sid, str(msg))
            logger.error("Scheduled message %s failed: %s", sid, msg)
        return sid

    def _loop(self) -> None:
        logger.info(
            "WhatsApp scheduled message dispatcher started (poll=%ss, jitter=%s-%ss, min_gap=%ss)",
            self.poll_seconds,
            self.jitter_min,
            self.jitter_max,
            self.min_gap_seconds,
        )
        while not self._stop_event.is_set():
            try:
                self.run_once()
            except Exception as exc:
                logger.error("Dispatcher tick error: %s", exc)
            self._stop_event.wait(self.poll_seconds)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="wa-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()


def get_schedule_store() -> Optional[SurrealScheduleStore]:
    url = os.environ.get("SURREAL_URL", "").strip()
    user = os.environ.get("SURREAL_USER", "").strip()
    password = os.environ.get("SURREAL_PASS", "").strip()
    if not (url and user and password):
        return None
    ns = os.environ.get("SURREAL_NS", "personal").strip() or "personal"
    db = os.environ.get("SURREAL_DB", "whatsapp").strip() or "whatsapp"
    max_pending = int(os.environ.get("WA_SCHEDULER_MAX_PENDING", str(DEFAULT_MAX_PENDING)))
    return SurrealScheduleStore(url=url, user=user, password=password, ns=ns, db=db, max_pending=max_pending)


def is_scheduler_enabled() -> bool:
    return os.environ.get("WA_SCHEDULER_ENABLED", "").strip().lower() in ("1", "true", "yes")
