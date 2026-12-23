import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from scheduled_messages import (
    ScheduledMessageDispatcher,
    SurrealScheduleStore,
    _make_schedule_id,
    _validate_schedule_id,
)


def _ok_resp(result):
    r = MagicMock()
    r.status_code = 200
    r.json.return_value = [{"status": "OK", "result": result}]
    return r


def _signin_resp():
    r = MagicMock()
    r.status_code = 200
    r.json.return_value = {"token": "jwt-test"}
    return r


class TestSurrealScheduleStore(unittest.TestCase):
    def test_schedule_id_validation(self):
        sid = _make_schedule_id("my-key-1")
        self.assertEqual(sid, _make_schedule_id("my-key-1"))
        self.assertEqual(_validate_schedule_id(sid), sid)
        with self.assertRaises(ValueError):
            _validate_schedule_id("bad; DROP TABLE scheduled_message;")

    @patch("scheduled_messages.requests.post")
    def test_schedule_iana_timezone_and_default_window(self, mock_post):
        now = datetime(2026, 12, 23, 6, 30, 0, tzinfo=timezone.utc)
        created_doc = {
            "id": "scheduled_message:sm_aaaaaaaaaaaaaaaaaaaaaaaa",
            "schedule_id": "sm_aaaaaaaaaaaaaaaaaaaaaaaa",
            "recipient": "17542026217",
            "message": "Hola",
            "timezone": "America/New_York",
            "send_at_local": "2026-12-23T09:15:00-05:00",
            "send_at_utc": "2026-12-23T14:15:00Z",
            "send_at_epoch": 1798035300,
            "not_after_utc": "2026-12-23T15:15:00Z",
            "not_after_epoch": 1798038900,
            "status": "pending",
        }
        mock_post.side_effect = [
            _signin_resp(),
            _ok_resp([{"total": 0}]),  # count_pending
            _ok_resp([created_doc]),  # CREATE
        ]

        store = SurrealScheduleStore("http://surrealdb.surrealdb.svc:8000", "whatsapp", "secret")
        res = store.schedule(
            recipient="17542026217",
            message="Hola",
            send_at="2026-12-23T09:15:00",
            tz_name="America/New_York",
            now=now,
        )
        self.assertTrue(res["success"])
        self.assertFalse(res["deduplicated"])
        self.assertEqual(res["scheduled"]["send_at_utc"], "2026-12-23T14:15:00Z")
        self.assertEqual(res["scheduled"]["not_after_utc"], "2026-12-23T15:15:00Z")

    def test_schedule_rejects_invalid_tz_and_past_time(self):
        store = SurrealScheduleStore("http://surrealdb.surrealdb.svc:8000", "whatsapp", "secret")
        now = datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone.utc)
        with self.assertRaises(ValueError):
            store.schedule("123", "hi", "2026-12-23T13:00:00", "Mars/Olympus", now=now)
        with self.assertRaises(ValueError):
            store.schedule("123", "hi", "2026-12-23T06:00:00", "America/New_York", now=now)
        with self.assertRaises(ValueError):
            store.schedule(
                "123",
                "hi",
                "2026-12-23T10:00:00",
                "America/New_York",
                not_after="2026-12-23T09:59:00",
                now=now,
            )

    @patch("scheduled_messages.requests.post")
    def test_schedule_idempotency_deduplicates(self, mock_post):
        now = datetime(2026, 12, 23, 6, 30, 0, tzinfo=timezone.utc)
        sid = _make_schedule_id("gc-business-inquiry-1")
        existing = {"schedule_id": sid, "status": "pending", "recipient": "17542026217"}
        mock_post.side_effect = [_signin_resp(), _ok_resp([existing])]

        store = SurrealScheduleStore("http://surrealdb.surrealdb.svc:8000", "whatsapp", "secret")
        res = store.schedule(
            recipient="17542026217",
            message="Hola",
            send_at="2026-12-23T09:15:00",
            tz_name="America/New_York",
            idempotency_key="gc-business-inquiry-1",
            now=now,
        )
        self.assertTrue(res["success"])
        self.assertTrue(res["deduplicated"])
        self.assertEqual(res["scheduled"]["schedule_id"], sid)

    @patch("scheduled_messages.requests.post")
    def test_schedule_enforces_max_pending_cap(self, mock_post):
        now = datetime(2026, 12, 23, 6, 30, 0, tzinfo=timezone.utc)
        mock_post.side_effect = [_signin_resp(), _ok_resp([{"total": 10}])]

        store = SurrealScheduleStore(
            "http://surrealdb.surrealdb.svc:8000", "whatsapp", "secret", max_pending=10
        )
        with self.assertRaises(ValueError) as ctx:
            store.schedule("17542026217", "Hola", "2026-12-23T09:15:00", "America/New_York", now=now)
        self.assertIn("limit reached", str(ctx.exception))

    @patch("scheduled_messages.requests.post")
    def test_cancel_pending_and_already_sent(self, mock_post):
        sid = _make_schedule_id("cancel-test")
        mock_post.side_effect = [
            _signin_resp(),
            _ok_resp([{"schedule_id": sid, "status": "cancelled"}]),
            _ok_resp([]),
            _ok_resp([{"schedule_id": sid, "status": "sent"}]),
        ]
        store = SurrealScheduleStore("http://surrealdb.surrealdb.svc:8000", "whatsapp", "secret")
        r1 = store.cancel(sid)
        self.assertTrue(r1["success"])
        self.assertEqual(r1["scheduled"]["status"], "cancelled")

        r2 = store.cancel(sid)
        self.assertFalse(r2["success"])
        self.assertIn("status 'sent'", r2["message"])


class TestScheduledMessageDispatcher(unittest.TestCase):
    def test_dispatcher_expires_stale_and_never_sends(self):
        store = MagicMock()
        store.expire_stale.return_value = [{"schedule_id": "sm_0000000000000001"}]
        store.next_due.return_value = None
        send_fn = MagicMock()

        dispatcher = ScheduledMessageDispatcher(
            store=store,
            send_fn=send_fn,
            jitter_min_seconds=0,
            jitter_max_seconds=0,
            time_fn=lambda: 1800000000.0,
        )
        self.assertIsNone(dispatcher.run_once())
        store.expire_stale.assert_called_once_with(1800000000)
        send_fn.assert_not_called()

    def test_dispatcher_claims_dispatches_and_marks_sent(self):
        store = MagicMock()
        store.expire_stale.return_value = []
        due = {
            "schedule_id": "sm_0000000000000002",
            "recipient": "584144871209",
            "message": "Ping test",
            "not_after_epoch": 1800003600,
        }
        store.next_due.return_value = due
        store.claim.return_value = due
        send_fn = MagicMock(return_value=(True, "sent ok"))

        dispatcher = ScheduledMessageDispatcher(
            store=store,
            send_fn=send_fn,
            jitter_min_seconds=0,
            jitter_max_seconds=0,
            min_gap_seconds=60,
            time_fn=lambda: 1800000000.0,
        )
        sid = dispatcher.run_once()
        self.assertEqual(sid, "sm_0000000000000002")
        send_fn.assert_called_once_with("584144871209", "Ping test")
        store.mark_sent.assert_called_once()
        store.mark_failed.assert_not_called()

        # Second call immediately within min_gap_seconds should be rate-limited
        self.assertIsNone(dispatcher.run_once())
        self.assertEqual(send_fn.call_count, 1)

    def test_dispatcher_marks_failed_on_send_error_without_retry(self):
        store = MagicMock()
        store.expire_stale.return_value = []
        due = {
            "schedule_id": "sm_0000000000000003",
            "recipient": "584144871209",
            "message": "Ping fail",
            "not_after_epoch": 1800003600,
        }
        store.next_due.return_value = due
        store.claim.return_value = due
        send_fn = MagicMock(return_value=(False, "bridge error"))

        dispatcher = ScheduledMessageDispatcher(
            store=store,
            send_fn=send_fn,
            jitter_min_seconds=0,
            jitter_max_seconds=0,
            time_fn=lambda: 1800000000.0,
        )
        sid = dispatcher.run_once()
        self.assertEqual(sid, "sm_0000000000000003")
        store.mark_failed.assert_called_once_with("sm_0000000000000003", "bridge error")
        store.mark_sent.assert_not_called()


if __name__ == "__main__":
    unittest.main()
