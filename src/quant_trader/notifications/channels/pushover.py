import requests
from contextlib import ExitStack
from pathlib import Path
from quant_trader.network import configure_proxy
from ..models import DeliveryError


class PushoverChannel:
    def __init__(self, token, user, device, transport=None, proxy=None):
        self.token = token
        self.user = user
        self.device = device
        self.transport = configure_proxy(transport or requests.Session(), proxy)

    def send(self, notification):
        payload = {
            "token": self.token, "user": self.user, "device": self.device,
            "title": notification.title, "message": notification.body,
            "priority": notification.priority, "timestamp": int(notification.created_at),
        }
        if notification.retention_seconds is not None:
            # Pushover ignores ttl for emergency messages; never silently lose retention.
            if notification.priority == 2:
                raise DeliveryError("pushover_emergency_retention_unsupported")
            payload["ttl"] = notification.retention_seconds
        try:
            with ExitStack() as stack:
                options = dict(timeout=3, allow_redirects=False)
                if notification.attachment_path:
                    path = Path(notification.attachment_path)
                    if not path.is_file() or not 0 < path.stat().st_size <= 5242880:
                        raise DeliveryError("pushover_attachment_missing_or_oversized")
                    stream = stack.enter_context(path.open("rb"))
                    if stream.read(8) != b"\x89PNG\r\n\x1a\n":
                        raise DeliveryError("pushover_attachment_not_png")
                    stream.seek(0)
                    options.update(files={"attachment": (path.name, stream, "image/png")}, timeout=(3, 15))
                response = self.transport.post("https://api.pushover.net/1/messages.json", data=payload,
                                               **options)
        except requests.RequestException:
            raise DeliveryError("network_error", retryable=True) from None
        if response.status_code >= 500:
            raise DeliveryError("pushover_server_error", retryable=True)
        if response.status_code == 429:
            raise DeliveryError("pushover_quota_exceeded")
        if response.status_code != 200:
            raise DeliveryError(f"pushover_http_{response.status_code}")
        try:
            data = response.json()
            if data.get("status") != 1:
                raise DeliveryError("pushover_rejected")
            return str(data["request"])
        except (ValueError, KeyError, TypeError, AttributeError):
            raise DeliveryError("pushover_invalid_response", retryable=True) from None

    def close(self):
        self.transport.close()
