import requests
from ..models import DeliveryError


class PushoverChannel:
    def __init__(self, token, user, device, transport=None, proxy=None):
        self.token = token
        self.user = user
        self.device = device
        self.transport = transport or requests.Session()
        if proxy is not None:
            self.transport.trust_env = False
            self.transport.proxies.update({"http": proxy, "https": proxy} if proxy else {})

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
            response = self.transport.post("https://api.pushover.net/1/messages.json", data=payload,
                                           timeout=3, allow_redirects=False)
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
