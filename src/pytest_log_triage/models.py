from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Category = Literal[
    "env_timeout",
    "connection_error",
    "contract_mismatch",
    "state_conflict",
    "assertion_bug",
    "flaky_test",
    "unknown",
]

VALID_CATEGORIES: tuple[str, ...] = (
    "env_timeout",
    "connection_error",
    "contract_mismatch",
    "state_conflict",
    "assertion_bug",
    "flaky_test",
    "unknown",
)


@dataclass
class FailureRecord:
    """Single failed test record collected from pytest."""

    nodeid: str
    phase: str
    exc_type: str
    exc_message: str
    top_frame: str
    traceback_excerpt: str
    captured_log: str = ""
    duration_s: float = 0.0


@dataclass
class FailureCluster:
    """Group of failures sharing the same root-cause fingerprint or high similarity."""

    fingerprint: str
    exc_type: str
    normalized_message: str
    top_frame: str
    representative: FailureRecord
    nodeids: list[str] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.nodeids)


@dataclass
class TriageDiagnosis:
    """Diagnosis result attached to a FailureCluster."""

    fingerprint: str
    category: str
    root_cause: str
    fix_suggestion: str
    evidence: str
    confidence: Literal["high", "medium", "low"]
    source: Literal["human_verified", "rule", "llm", "llm_fallback"]
    needs_review: bool = False
    review_reason: str = ""
    tokens_used: int = 0


@dataclass
class KBEntry:
    """Human-verified correction stored in triage_kb.json."""

    fingerprint: str
    exc_type: str
    normalized_message: str
    top_frame: str
    category: str
    root_cause: str
    fix_suggestion: str
    wrong_ai_diagnosis: str = ""
    mistake_reason: str = ""
    verified_by: str = "human"
    updated_at: str = ""
