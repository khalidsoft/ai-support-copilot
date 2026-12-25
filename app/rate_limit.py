from collections import defaultdict, deque
from hashlib import sha256
from threading import Lock
from time import monotonic


_requests: dict[str, deque[float]] = defaultdict(deque)
_lock = Lock()


def check_rate_limit(
    identity: str,
    maximum_requests: int,
    window_seconds: int,
) -> int | None:
    if maximum_requests <= 0 or window_seconds <= 0:
        return 0

    key = sha256(identity.encode("utf-8")).hexdigest()
    now = monotonic()

    with _lock:
        timestamps = _requests[key]
        cutoff = now - window_seconds
        while timestamps and timestamps[0] <= cutoff:
            timestamps.popleft()

        if len(timestamps) >= maximum_requests:
            return max(1, int(timestamps[0] + window_seconds - now))

        timestamps.append(now)
        return None


def reset_rate_limits() -> None:
    with _lock:
        _requests.clear()
