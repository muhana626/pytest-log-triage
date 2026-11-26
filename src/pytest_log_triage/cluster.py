from __future__ import annotations

import hashlib
import re
from typing import Iterable

from .models import FailureCluster, FailureRecord

# Dynamic tokens stripped during normalization so identical errors share one fingerprint.
_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # ISO / standard timestamps: 2026-11-26 22:45:01.123 or 2026-11-26T22:45:01Z
    (re.compile(r"\b\d{4}-\d{2}-\d{2}[T\s]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?Z?\b"), "<TS>"),
    # UUIDs
    (re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"), "<UUID>"),
    # IPv4 + optional port
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?\b"), "<ADDR>"),
    # host:port style endpoints (e.g. simulator:50051, localhost:8080); exclude source file:line like foo.py:42
    (re.compile(r"(?<!\.)\b([a-zA-Z0-9_-]+):\d{4,5}\b"), r"\1:<PORT>"),
    # Hex addresses (e.g. 0x7f9a12c0)
    (re.compile(r"\b0x[0-9a-fA-F]+\b"), "<HEX>"),
    # Key=value numeric IDs / ports / timeouts (e.g. req_id=98213, port=50123, 3000ms)
    (re.compile(r"\b\d+(?:\.\d+)?\s*(?:ms|s|us|ns)\b", re.IGNORECASE), "<DUR>"),
    (re.compile(r"\b\d{2,}\b"), "<NUM>"),
]

_TOKEN_RE = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*|<[A-Z]+>")


def normalize_text(text: str) -> str:
    """Replace volatile fields (timestamps, ports, UUIDs, numbers) with stable placeholders."""
    cleaned = " ".join((text or "").strip().split())
    for pattern, repl in _PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    return cleaned


def compute_fingerprint(exc_type: str, normalized_message: str, top_frame: str) -> str:
    """Compute a deterministic short fingerprint ID (e.g. fp_a1b2c3d4)."""
    raw = f"{exc_type.strip()}|{normalized_message.strip()}|{top_frame.strip()}"
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
    return f"fp_{digest}"


def tokenize(text: str) -> set[str]:
    """Extract lowercase identifier tokens for lightweight similarity comparison."""
    return {t.lower() for t in _TOKEN_RE.findall(text or "")}


def jaccard_similarity(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def cluster_failures(
    records: Iterable[FailureRecord],
    similarity_threshold: float = 0.72,
) -> list[FailureCluster]:
    """
    Two-stage zero-token failure clustering:
      1. Exact fingerprint grouping on (exc_type, normalized_message, top_frame).
      2. Lightweight token-Jaccard merge for same exc_type variants above threshold.
    """
    exact_groups: dict[str, FailureCluster] = {}

    for rec in records:
        norm_msg = normalize_text(rec.exc_message)
        norm_frame = rec.top_frame.strip()
        fp = compute_fingerprint(rec.exc_type, norm_msg, norm_frame)
        if fp not in exact_groups:
            exact_groups[fp] = FailureCluster(
                fingerprint=fp,
                exc_type=rec.exc_type,
                normalized_message=norm_msg,
                top_frame=norm_frame,
                representative=rec,
                nodeids=[rec.nodeid],
            )
        else:
            exact_groups[fp].nodeids.append(rec.nodeid)

    # Stage 2: merge near-duplicate clusters sharing the same exception type.
    merged: list[FailureCluster] = []
    for cluster in sorted(exact_groups.values(), key=lambda c: (-c.count, c.fingerprint)):
        c_tokens = tokenize(f"{cluster.normalized_message} {cluster.top_frame}")
        attached = False
        for existing in merged:
            if existing.exc_type != cluster.exc_type:
                continue
            e_tokens = tokenize(f"{existing.normalized_message} {existing.top_frame}")
            if jaccard_similarity(c_tokens, e_tokens) >= similarity_threshold:
                existing.nodeids.extend(cluster.nodeids)
                attached = True
                break
        if not attached:
            merged.append(cluster)

    merged.sort(key=lambda c: (-c.count, c.fingerprint))
    return merged
