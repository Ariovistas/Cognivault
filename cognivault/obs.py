"""Logging and metrics (plan C017).

* JSON log lines with a request ID, and redaction of anything that looks
  like a password, token, cookie or API key.
* In-process counters and latency histograms, exposed at
  ``/api/v1/admin/metrics`` in Prometheus text format.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import defaultdict

SENSITIVE_KEYS = re.compile(r"pass(word)?|secret|token|api[_-]?key|authorization|cookie|csrf|bootstrap", re.I)
_INLINE = re.compile(r"(?i)\b(password|token|api[_-]?key|secret)\s*[=:]\s*\S+")
_BEARER = re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]+")


def redact(value):
    if isinstance(value, dict):
        return {k: ("[redacted]" if SENSITIVE_KEYS.search(str(k)) else redact(v)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return _BEARER.sub("Bearer [redacted]", _INLINE.sub(lambda m: f"{m.group(1)}=[redacted]", value))
    return value


class JsonFormatter(logging.Formatter):
    RESERVED = set(vars(logging.LogRecord("", 0, "", 0, "", None, None)))

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(record.created)),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for k, v in record.__dict__.items():
            if k not in self.RESERVED and k not in payload and not k.startswith("_"):
                payload[k] = v
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(redact(payload), default=str)


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger("cognivault")
    if any(isinstance(h.formatter, JsonFormatter) for h in root.handlers):
        return
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    root.setLevel(level)
    root.propagate = False


BUCKETS = (5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000)


class Metrics:
    def __init__(self):
        self.lock = threading.Lock()
        self.counters: dict[tuple, int] = defaultdict(int)
        self.hist: dict[str, list[int]] = defaultdict(lambda: [0] * (len(BUCKETS) + 1))
        self.sums: dict[str, float] = defaultdict(float)
        self.started = time.time()

    def inc(self, name: str, **labels) -> None:
        with self.lock:
            self.counters[(name, tuple(sorted(labels.items())))] += 1

    def observe(self, name: str, ms: float) -> None:
        with self.lock:
            idx = next((i for i, b in enumerate(BUCKETS) if ms <= b), len(BUCKETS))
            self.hist[name][idx] += 1
            self.sums[name] += ms

    def prometheus(self, gauges: dict[str, float] | None = None) -> str:
        lines = [f"cognivault_uptime_seconds {time.time() - self.started:.0f}"]
        with self.lock:
            for (name, labels), v in sorted(self.counters.items()):
                lab = ",".join(f'{k}="{val}"' for k, val in labels)
                lines.append(f"cognivault_{name}{{{lab}}} {v}")
            for name, counts in sorted(self.hist.items()):
                total = 0
                for b, c in zip(list(BUCKETS) + ["+Inf"], counts):
                    total += c
                    lines.append(f'cognivault_{name}_ms_bucket{{le="{b}"}} {total}')
                lines.append(f"cognivault_{name}_ms_count {total}")
                lines.append(f"cognivault_{name}_ms_sum {self.sums[name]:.1f}")
        for k, v in (gauges or {}).items():
            lines.append(f"cognivault_{k} {v}")
        return "\n".join(lines) + "\n"
