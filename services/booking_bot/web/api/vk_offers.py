"""Signed attribution only, never customer authentication or reservation."""
import base64
import hashlib
import hmac
import json
import re
import time

TTL = 48 * 3600
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{1,512}\.[0-9a-f]{64}")


def read_offer(token, key, business_id, *, redeem=False, now=None):
    if not isinstance(token, str) or not TOKEN_RE.fullmatch(token) or len(key) < 32:
        return None
    try:
        encoded, signature = token.split(".")
        expected = hmac.new(key, b"servgo-vk-offer-v1:" + encoded.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            return None
        value = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        if set(value) != {"business", "service", "resource", "day", "time", "issued", "nonce"}:
            return None
        if any(type(value[k]) is not int or value[k] <= 0 for k in ("business", "service", "resource", "issued")):
            return None
        if value["business"] != business_id or not re.fullmatch(r"[0-9a-f]{32}", value["nonce"]):
            return None
        current = int(time.time() if now is None else now)
        if value["issued"] > current + 60 or (redeem and current - value["issued"] > TTL):
            return None
        return value
    except (ValueError, TypeError, KeyError, UnicodeError):
        return None


def matches_booking(value, body, service_ids):
    return (service_ids == [value["service"]] and body.employee_id == value["resource"]
            and body.date.isoformat() == value["day"] and body.time == value["time"]
            and not body.repeat_weeks and not body.additional_service_ids
            and not body.is_solo_booking)


def offer_digest(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()
