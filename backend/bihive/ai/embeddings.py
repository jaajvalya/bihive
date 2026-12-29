"""Term vectors for search. The built-in version hashes word parts, so it needs no model."""

import hashlib
import math
import re

from ..db import EMBEDDING_DIMENSIONS


def _features(text: str):
    for word in re.findall(r"[a-z0-9]+", text.lower()):
        yield word, 2.0
        padded = f"^{word}$"
        for size in (3, 4):
            for start in range(len(padded) - size + 1):
                yield padded[start : start + size], 1.0


def built_in(text: str) -> list[float]:
    vector = [0.0] * EMBEDDING_DIMENSIONS
    for feature, weight in _features(text):
        digest = hashlib.blake2b(feature.encode(), digest_size=5).digest()
        index = int.from_bytes(digest[:4]) % EMBEDDING_DIMENSIONS
        vector[index] += weight if digest[4] & 1 else -weight
    length = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [v / length for v in vector]


def embed(text: str) -> list[float]:
    """Uses the configured embedding model and falls back to the built-in vectors."""
    from .provider import embed_with_model

    return embed_with_model(text) or built_in(text)


def similarity(left: list[float] | None, right: list[float] | None) -> float:
    if not left or not right:
        return 0.0
    return sum(a * b for a, b in zip(left, right, strict=False))
