from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from .cluster import jaccard_similarity, tokenize
from .models import FailureCluster, KBEntry


class KnowledgeBase:
    """
    Local git-friendly knowledge base (triage_kb.json) supporting:
      1. Exact fingerprint override (human_verified -> 0-token deterministic replay).
      2. Lightweight similarity retrieval for Few-Shot mistake-book prompting.
    """

    def __init__(self, path: str | Path = "triage_kb.json") -> None:
        self.path = Path(path)
        self.entries: dict[str, KBEntry] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            self.entries = {}
            return
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.entries = {
            item["fingerprint"]: KBEntry(**item)
            for item in raw.get("entries", [])
            if isinstance(item, dict) and "fingerprint" in item
        }

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "entries": [asdict(e) for e in sorted(self.entries.values(), key=lambda x: x.fingerprint)],
        }
        self.path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def lookup_exact(self, fingerprint: str) -> KBEntry | None:
        return self.entries.get(fingerprint)

    def retrieve_similar(self, cluster: FailureCluster, top_k: int = 3, min_score: float = 0.25) -> list[KBEntry]:
        """Find top-k historically corrected entries similar to this cluster for Few-Shot prompting."""
        query_tokens = tokenize(f"{cluster.exc_type} {cluster.normalized_message} {cluster.top_frame}")
        scored: list[tuple[float, KBEntry]] = []
        for entry in self.entries.values():
            if entry.fingerprint == cluster.fingerprint:
                continue
            entry_tokens = tokenize(f"{entry.exc_type} {entry.normalized_message} {entry.top_frame}")
            score = jaccard_similarity(query_tokens, entry_tokens)
            if entry.exc_type == cluster.exc_type:
                score = min(1.0, score + 0.15)
            if score >= min_score:
                scored.append((score, entry))
        scored.sort(key=lambda pair: (-pair[0], pair[1].fingerprint))
        return [entry for _, entry in scored[:top_k]]

    def upsert_correction(
        self,
        *,
        fingerprint: str,
        category: str,
        root_cause: str,
        fix_suggestion: str = "",
        exc_type: str = "",
        normalized_message: str = "",
        top_frame: str = "",
        wrong_ai_diagnosis: str = "",
        mistake_reason: str = "",
    ) -> KBEntry:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        existing = self.entries.get(fingerprint)
        entry = KBEntry(
            fingerprint=fingerprint,
            exc_type=exc_type or (existing.exc_type if existing else ""),
            normalized_message=normalized_message or (existing.normalized_message if existing else ""),
            top_frame=top_frame or (existing.top_frame if existing else ""),
            category=category,
            root_cause=root_cause,
            fix_suggestion=fix_suggestion or (existing.fix_suggestion if existing else "按人工确认的根因排查处理。"),
            wrong_ai_diagnosis=wrong_ai_diagnosis or (existing.wrong_ai_diagnosis if existing else ""),
            mistake_reason=mistake_reason or (existing.mistake_reason if existing else ""),
            verified_by="human",
            updated_at=now,
        )
        self.entries[fingerprint] = entry
        self.save()
        return entry


def save_last_run_index(
    clusters: list[FailureCluster],
    diagnoses=None,
    cache_dir: str | Path = ".triage_cache",
) -> Path:
    """Store latest cluster metadata and AI guesses so interactive `correct` needs zero flags."""
    target = Path(cache_dir) / "last_run.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    diag_map = {d.fingerprint: d for d in (diagnoses or [])}
    data = {}
    for c in clusters:
        d = diag_map.get(c.fingerprint)
        data[c.fingerprint] = {
            "exc_type": c.exc_type,
            "normalized_message": c.normalized_message,
            "top_frame": c.top_frame,
            "count": c.count,
            "ai_category": d.category if d else "",
            "ai_root_cause": d.root_cause if d else "",
            "ai_source": d.source if d else "",
        }
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def load_last_run_index(cache_dir: str | Path = ".triage_cache") -> dict[str, dict]:
    target = Path(cache_dir) / "last_run.json"
    if not target.exists():
        return {}
    return json.loads(target.read_text(encoding="utf-8"))
