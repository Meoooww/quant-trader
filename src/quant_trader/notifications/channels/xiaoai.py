"""Speak through a Home Assistant Xiaomi Home notify entity."""
import json
from socket import gaierror, timeout
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

from ..models import DeliveryError


class XiaoaiChannel:
    def __init__(self, url, token, entity_id):
        self.url = url + "/api/services/notify/send_message"
        self.entity_id = entity_id
        # The Mac reaches HA through UTM's local network, never the HTTP proxy.
        self.transport = build_opener(ProxyHandler({}))
        self.token = token

    def send(self, notification):
        message = json.dumps([f"{notification.title}\n{notification.body}"], ensure_ascii=False)
        payload = json.dumps({"entity_id": self.entity_id, "message": message},
                             ensure_ascii=False).encode()
        request = Request(self.url, data=payload,
                          headers={"Authorization": f"Bearer {self.token}",
                                   "Content-Type": "application/json"})
        try:
            with self.transport.open(request, timeout=15) as response:
                status = response.status
        except HTTPError as exc:
            status = exc.code
        except (TimeoutError, timeout):
            raise DeliveryError("delivery_unknown") from None
        except URLError as exc:
            reason = exc.reason
            if isinstance(reason, gaierror):
                raise DeliveryError("ha_dns_error", retryable=True) from None
            if isinstance(reason, OSError) and reason.errno in (65, 101, 113):
                raise DeliveryError("ha_network_unreachable", retryable=True) from None
            raise DeliveryError("connection_error", retryable=True) from None
        if status != 200:
            raise DeliveryError(f"ha_http_{status}")
        return self.entity_id

    def close(self):
        self.transport.close()
