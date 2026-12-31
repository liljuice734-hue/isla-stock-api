"""Passwords, sign-in tokens and app keys. Only their hashes are stored."""

import hashlib
import hmac
import secrets
import threading
import time
from datetime import UTC, datetime, timedelta

ROLES = ("viewer", "staff", "admin")
_N, _R, _P = 2**14, 8, 1


def now(**ahead) -> str:
    return (datetime.now(UTC) + timedelta(**ahead)).strftime("%Y-%m-%dT%H:%M:%SZ")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P)
    return f"{salt.hex()}:{digest.hex()}"


# Checked when the email is unknown, so that the answer takes the same time.
_NOBODY = hash_password(secrets.token_hex(16))


def right_password(password: str, stored: str | None) -> bool:
    salt, digest = (stored or _NOBODY).split(":")
    found = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=_N, r=_R, p=_P)
    return hmac.compare_digest(found.hex(), digest) and stored is not None


def new_secret(prefix: str) -> tuple[str, str]:
    """A random secret to show once, and the hash to store."""
    value = f"{prefix}_{secrets.token_urlsafe(32)}"
    return value, digest(value)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class Limit:
    """Counts wrong passwords in memory. The count is lost when the server restarts."""

    def __init__(self, tries: int = 5, minutes: int = 15):
        self.tries, self.seconds = tries, minutes * 60
        self._seen: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def wait(self, who: str) -> int:
        """Seconds to wait, or 0."""
        with self._lock:
            start = time.monotonic() - self.seconds
            for name in [n for n, times in self._seen.items() if times[-1] < start]:
                del self._seen[name]
            times = [t for t in self._seen.get(who, []) if t >= start]
            return int(times[-self.tries] - start) + 1 if len(times) >= self.tries else 0

    def wrong(self, who: str) -> None:
        with self._lock:
            self._seen.setdefault(who, []).append(time.monotonic())

    def right(self, who: str) -> None:
        with self._lock:
            self._seen.pop(who, None)
