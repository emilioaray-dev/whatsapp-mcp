"""SurrealDB 4.x HTTP cache for WhatsApp audio transcripts (fail-open).

Authenticates as a database-level EDITOR user via POST /signin (NS/DB/user/pass) and uses
the returned Bearer JWT on POST /sql. Automatically refreshes the JWT on HTTP 401.

Configured via environment variables:
  SURREAL_URL  (e.g. http://surrealdb.surrealdb.svc:8000)
  SURREAL_USER (database-level EDITOR user for personal/whatsapp)
  SURREAL_PASS
  SURREAL_NS   (default: personal)
  SURREAL_DB   (default: whatsapp)
"""

import hashlib
import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional

import requests

TIMEOUT = (3, 10)


def _record_key(chat_jid: str, message_id: str) -> str:
    digest = hashlib.sha256(f"{chat_jid}\0{message_id}".encode("utf-8")).hexdigest()[:32]
    return f"t_{digest}"


class SurrealTranscriptCache:
    def __init__(self, url: str, user: str, password: str, ns: str = "personal", db: str = "whatsapp"):
        self.url = url.rstrip("/")
        self.user = user
        self.password = password
        self.ns = ns
        self.db = db
        self._token: Optional[str] = None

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
                self._token = tok
                return tok
            return None
        except Exception:
            return None

    def _sql(self, query: str) -> Optional[Any]:
        token = self._token or self._signin()
        if not token:
            return None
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
                        return None
                    continue
                if resp.status_code != 200:
                    return None
                payload = resp.json()
                if not isinstance(payload, list) or not payload:
                    return None
                first = payload[-1]
                if first.get("status") != "OK":
                    return None
                return first.get("result")
            except Exception:
                return None
        return None

    def get(self, chat_jid: str, message_id: str) -> Optional[Dict[str, Any]]:
        rec_id = _record_key(chat_jid, message_id)
        rows = self._sql(f"SELECT * FROM transcript:{rec_id};")
        if isinstance(rows, list) and rows and isinstance(rows[0], dict) and rows[0].get("text"):
            return rows[0]
        return None

    def put(
        self,
        chat_jid: str,
        message_id: str,
        sha256: str,
        text: str,
        language: str,
        duration_ms: int,
    ) -> bool:
        rec_id = _record_key(chat_jid, message_id)
        doc = {
            "chat_jid": chat_jid,
            "message_id": message_id,
            "sha256": sha256,
            "text": text,
            "language": language,
            "duration_ms": duration_ms,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        res = self._sql(f"UPSERT transcript:{rec_id} CONTENT {json.dumps(doc, ensure_ascii=False)};")
        return res is not None


def get_transcript_cache() -> Optional[SurrealTranscriptCache]:
    url = os.environ.get("SURREAL_URL", "").strip()
    user = os.environ.get("SURREAL_USER", "").strip()
    password = os.environ.get("SURREAL_PASS", "").strip()
    if not (url and user and password):
        return None
    ns = os.environ.get("SURREAL_NS", "personal").strip() or "personal"
    db = os.environ.get("SURREAL_DB", "whatsapp").strip() or "whatsapp"
    return SurrealTranscriptCache(url=url, user=user, password=password, ns=ns, db=db)
