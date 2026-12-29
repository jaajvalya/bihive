"""Result cache: Redis when configured, otherwise memory."""

import json
import threading
import time
from collections import OrderedDict
from functools import lru_cache

from ..config import get_settings


class MemoryCache:
    def __init__(self, entries: int = 500):
        self._entries, self._data, self._lock = entries, OrderedDict(), threading.Lock()

    def get(self, key: str):
        with self._lock:
            found = self._data.get(key)
            if not found or found[0] < time.monotonic():
                self._data.pop(key, None)
                return None
            self._data.move_to_end(key)
            return json.loads(found[1])

    def put(self, key: str, value, seconds: int) -> None:
        with self._lock:
            self._data[key] = (time.monotonic() + seconds, json.dumps(value))
            self._data.move_to_end(key)
            while len(self._data) > self._entries:
                self._data.popitem(last=False)

    def increment(self, key: str, seconds: int) -> int:
        with self._lock:
            expires, value = self._data.get(key, (0, "0"))
            now = time.monotonic()
            count = int(value) + 1 if expires > now else 1
            self._data[key] = (expires if expires > now else now + seconds, str(count))
            return count

    def ping(self) -> bool:
        return True


class RedisCache:
    def __init__(self, url: str):
        import redis

        self._client = redis.Redis.from_url(url, socket_timeout=2, socket_connect_timeout=2)

    def get(self, key: str):
        found = self._client.get(key)
        return json.loads(found) if found else None

    def put(self, key: str, value, seconds: int) -> None:
        self._client.set(key, json.dumps(value), ex=seconds)

    def increment(self, key: str, seconds: int) -> int:
        pipeline = self._client.pipeline()
        pipeline.incr(key)
        pipeline.expire(key, seconds, nx=True)
        return int(pipeline.execute()[0])

    def ping(self) -> bool:
        return bool(self._client.ping())


@lru_cache
def cache():
    url = get_settings().redis_url
    return RedisCache(url) if url else MemoryCache()
