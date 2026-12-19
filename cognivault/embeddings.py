"""Embedding adapters (plan C006).

* HashingEmbedder (default): offline, no downloads. Hashes words, word
  bigrams and character trigrams into a fixed vector. It catches spelling
  variants and shared phrasing, but it is not a true semantic model.
* OllamaEmbedder (optional): real local semantic embeddings through Ollama.

Every vector is validated (count, dimension, finite values, non-zero norm),
normalized and stored with the embedder's fingerprint. Search never mixes
vectors from two fingerprints.
"""

from __future__ import annotations

import hashlib
import json
import math
import urllib.error
import urllib.request

import numpy as np

from .config import Settings
from .textutil import STOPWORDS, stem, words

MAX_BATCH = 32
MAX_INPUT_CHARS = 8000


class EmbedderUnavailable(RuntimeError):
    """The embedding runtime cannot be reached: search falls back to lexical only."""


class EmbeddingInvalid(RuntimeError):
    """The runtime answered, but with vectors we must not store."""


def validate_vectors(arr: np.ndarray, expected_rows: int, dim: int | None = None) -> np.ndarray:
    if arr.ndim != 2 or arr.shape[0] != expected_rows:
        raise EmbeddingInvalid(f"expected {expected_rows} vectors, got shape {arr.shape}")
    if dim is not None and arr.shape[1] != dim:
        raise EmbeddingInvalid(f"expected dimension {dim}, got {arr.shape[1]}")
    if not np.all(np.isfinite(arr)):
        raise EmbeddingInvalid("vector contains NaN or infinity")
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    if np.any(norms == 0):
        raise EmbeddingInvalid("vector has zero length")
    return (arr / norms).astype(np.float32)


class HashingEmbedder:
    dim = 1024

    @property
    def fingerprint(self) -> str:
        return f"hashing-v1-d{self.dim}"

    def _features(self, text: str) -> dict[str, float]:
        feats: dict[str, float] = {}
        toks = [stem(w) for w in words(text) if w not in STOPWORDS]
        for t in toks:
            feats["w:" + t] = feats.get("w:" + t, 0) + 1.0
            padded = f"#{t}#"
            for i in range(len(padded) - 2):
                k = "c:" + padded[i : i + 3]
                feats[k] = feats.get(k, 0) + 0.3
        for a, b in zip(toks, toks[1:]):
            k = f"b:{a}_{b}"
            feats[k] = feats.get(k, 0) + 0.7
        return feats

    def embed(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            for feat, weight in self._features(text[:MAX_INPUT_CHARS]).items():
                h = int.from_bytes(hashlib.blake2b(feat.encode(), digest_size=8).digest(), "little")
                idx, sign = h % self.dim, (1.0 if (h >> 63) & 1 else -1.0)
                out[row, idx] += sign * math.log1p(weight)  # sublinear term weighting
            norm = np.linalg.norm(out[row])
            if norm > 0:
                out[row] /= norm
            else:
                out[row, 0] = 1.0  # empty text: a fixed unit vector, never a zero vector
        return out

    def probe(self) -> dict:
        return {"ok": True, "fingerprint": self.fingerprint, "dim": self.dim}


class OllamaEmbedder:
    def __init__(self, url: str, model: str, timeout: float = 120):
        self.url = url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.dim: int | None = None

    @property
    def fingerprint(self) -> str:
        return f"ollama:{self.model}"

    def _call(self, texts: list[str]) -> np.ndarray:
        body = json.dumps({"model": self.model, "input": texts, "truncate": False}).encode()
        req = urllib.request.Request(self.url + "/api/embed", data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            raise EmbeddingInvalid(f"Ollama rejected the input (HTTP {exc.code})") from exc
        except Exception as exc:  # network, model missing, etc.
            raise EmbedderUnavailable(f"Ollama embeddings unavailable: {exc}") from exc
        try:
            arr = np.asarray(data["embeddings"], dtype=np.float32)
        except (KeyError, TypeError, ValueError) as exc:
            raise EmbeddingInvalid("Ollama returned an unexpected response") from exc
        arr = validate_vectors(arr, len(texts), self.dim)
        self.dim = self.dim or arr.shape[1]
        return arr

    def embed(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim or 1), dtype=np.float32)
        too_long = [i for i, t in enumerate(texts) if len(t) > MAX_INPUT_CHARS]
        if too_long:
            raise EmbeddingInvalid(f"{len(too_long)} input(s) exceed {MAX_INPUT_CHARS} characters")
        parts = [self._call(texts[i : i + MAX_BATCH]) for i in range(0, len(texts), MAX_BATCH)]
        return np.vstack(parts)

    def probe(self) -> dict:
        try:
            v = self.embed(["probe"])
            return {"ok": True, "fingerprint": self.fingerprint, "dim": int(v.shape[1])}
        except (EmbedderUnavailable, EmbeddingInvalid) as exc:
            return {"ok": False, "fingerprint": self.fingerprint, "error": str(exc)}


def get_embedder(settings: Settings):
    if settings.embedder == "ollama":
        return OllamaEmbedder(settings.ollama_url, settings.ollama_embed_model)
    return HashingEmbedder()
