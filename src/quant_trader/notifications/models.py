from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import time


EVENT_SUBMIT_FAILED = "quantTraderSubmitFailed"


@dataclass(frozen=True)
class Notification:
    event_id: str
    title: str
    body: str
    created_at: float
    expires_at: float
    priority: int = 0
    category: str = "general"
    # Mobile retention is independent of the queue deadline. None uses the
    # category policy; explicit 0 means unlimited, positive values mean seconds.
    retention_seconds: int | None = None
    # Immutable local PNG retained for durable retries; text notices omit it.
    attachment_path: str | None = None

    @property
    def short_id(self):
        return self.event_id[:12]

    def to_json(self):
        payload = asdict(self)
        if self.attachment_path is None:
            payload.pop("attachment_path")
        return json.dumps(payload, ensure_ascii=False)

    @classmethod
    def create(cls, identity, title, message, ttl=300, now=None, priority=0, *, category="general"):
        now = time.time() if now is None else now
        encoded = json.dumps(identity, ensure_ascii=False, separators=(",", ":"))
        event_id = sha256(encoded.encode()).hexdigest()
        stamp = datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds")
        body = f"{message}\n本地接收 {stamp}\n#{event_id[:12]}"
        return cls(event_id, title, body, now, now + ttl, priority, category)


class DeliveryError(Exception):
    def __init__(self, code, retryable=False):
        super().__init__(code)
        self.code = code
        self.retryable = retryable
