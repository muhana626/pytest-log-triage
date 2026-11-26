from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from pytest_log_triage.analyzer import (
    MockLLMAnalyzer,
    OpenAICompatibleAnalyzer,
    RuleOnlyAnalyzer,
    diagnose_clusters,
    resolve_llm_config,
    verify_evidence,
)
from pytest_log_triage.cluster import cluster_failures
from pytest_log_triage.knowledge import KnowledgeBase
from pytest_log_triage.models import FailureRecord

GOLDEN_PATH = Path(__file__).parent / "golden_cases.json"


def load_expanded_failures() -> tuple[list[FailureRecord], dict[str, str]]:
    spec = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    records: list[FailureRecord] = []
    expected_by_nodeid: dict[str, str] = {}

    for tpl in spec["templates"]:
        for i in range(tpl["repeat"]):
            msg = tpl["message_template"].format(
                idx=i % 59,
                port=50100 + i,
                dur=3000 + i * 10,
                recipe=100 + i,
                actual=(i % 59) + 5,
            )
            nodeid = f"eval/{tpl['name']}.py::test_case_{i}"
            records.append(
                FailureRecord(
                    nodeid=nodeid,
                    phase="call",
                    exc_type=tpl["exc_type"],
                    exc_message=msg,
                    top_frame=tpl["top_frame"],
                    traceback_excerpt=f"{tpl['exc_type']}: {msg}",
                )
            )
            expected_by_nodeid[nodeid] = tpl["expected_category"]

    return records, expected_by_nodeid


def main() -> int:
    parser = argparse.ArgumentParser(description="Run clustering & triage accuracy benchmark.")
    parser.add_argument("--mode", choices=("rule", "mock", "llm"), default="rule")
    parser.add_argument("--provider", default="auto")
    parser.add_argument("--kb", default="")
    args = parser.parse_args()

    records, expected_by_nodeid = load_expanded_failures()
    t0 = time.perf_counter()
    clusters = cluster_failures(records)

    kb = KnowledgeBase(args.kb) if args.kb else KnowledgeBase(Path("__nonexistent_eval_kb__.json"))
    if args.mode == "mock":
        analyzer = MockLLMAnalyzer()
    elif args.mode == "llm":
        cfg = resolve_llm_config(args.provider)
        analyzer = OpenAICompatibleAnalyzer(api_key=cfg.api_key, base_url=cfg.base_url, model=cfg.model)
    else:
        analyzer = RuleOnlyAnalyzer()

    diagnoses, kb_hits, calls, total_tokens = diagnose_clusters(clusters, kb, analyzer, max_workers=4)
    elapsed = time.perf_counter() - t0

    correct_clusters = 0
    grounded_clusters = 0
    for cluster, diag in zip(clusters, diagnoses):
        expected_cat = expected_by_nodeid[cluster.representative.nodeid]
        if diag.category == expected_cat:
            correct_clusters += 1
        if verify_evidence(diag.evidence, cluster.representative):
            grounded_clusters += 1

    total_failures = len(records)
    num_clusters = len(clusters)
    call_saving = (1.0 - (calls / total_failures)) * 100.0
    acc = (correct_clusters / num_clusters) * 100.0 if num_clusters else 0.0
    grounding_rate = (grounded_clusters / num_clusters) * 100.0 if num_clusters else 0.0

    llm_live = sum(1 for d in diagnoses if d.source == "llm")
    llm_fallbacks = sum(1 for d in diagnoses if d.source == "llm_fallback")
    print("=== pytest-log-triage Benchmark & Golden Eval ===")
    print(f"Mode                 : {args.mode}")
    print(f"Raw failures         : {total_failures}")
    print(f"Clustered groups     : {num_clusters} (expected: 6)")
    print(f"Baseline naive calls : {total_failures} calls (1 per failure)")
    print(f"Actual triage calls  : {calls} calls | KB hits: {kb_hits} | Call reduction: {call_saving:.1f}%")
    if args.mode == "llm":
        print(f"LLM live / fallback  : {llm_live} live / {llm_fallbacks} fallback")
    print(f"Category accuracy    : {correct_clusters}/{num_clusters} ({acc:.1f}%)")
    print(f"Evidence grounding   : {grounded_clusters}/{num_clusters} ({grounding_rate:.1f}%)")
    print(f"Total tokens / time  : {total_tokens} tokens / {elapsed:.3f}s")
    return 0 if num_clusters == 6 and acc >= 80.0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
