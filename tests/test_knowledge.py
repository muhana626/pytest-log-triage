from pytest_log_triage.analyzer import MockLLMAnalyzer, diagnose_clusters, verify_evidence
from pytest_log_triage.cluster import cluster_failures
from pytest_log_triage.knowledge import KnowledgeBase
from pytest_log_triage.models import FailureRecord


def test_exact_human_override_bypasses_analyzer(tmp_path):
    kb_file = tmp_path / "triage_kb.json"
    kb = KnowledgeBase(kb_file)

    rec = FailureRecord(
        nodeid="tests/test_arm.py::test_pick",
        phase="call",
        exc_type="TimeoutError",
        exc_message="RPC call to simulator:50051 timed out after 3000ms",
        top_frame="rpc_proxy.py:88",
        traceback_excerpt="TimeoutError: RPC call to simulator:50051 timed out after 3000ms",
    )
    clusters = cluster_failures([rec])
    fp = clusters[0].fingerprint

    kb.upsert_correction(
        fingerprint=fp,
        category="env_timeout",
        root_cause="模拟器共享端口未释放导致抢占",
        fix_suggestion="检查 fixture teardown 清理逻辑",
        exc_type=clusters[0].exc_type,
        normalized_message=clusters[0].normalized_message,
        top_frame=clusters[0].top_frame,
    )

    # Reload from disk to ensure persistence
    kb_reloaded = KnowledgeBase(kb_file)
    diagnoses, kb_hits, analyzer_calls, total_tokens = diagnose_clusters(clusters, kb_reloaded, MockLLMAnalyzer())

    assert kb_hits == 1
    assert analyzer_calls == 0
    assert total_tokens == 0
    assert diagnoses[0].source == "human_verified"
    assert "共享端口" in diagnoses[0].root_cause


def test_similar_mistake_retrieval_for_few_shot(tmp_path):
    kb = KnowledgeBase(tmp_path / "triage_kb.json")
    kb.upsert_correction(
        fingerprint="fp_old12345",
        category="env_timeout",
        root_cause="模拟器端口抢占",
        fix_suggestion="隔离端口",
        exc_type="TimeoutError",
        normalized_message="RPC call to simulator:<PORT> timed out after <DUR>",
        top_frame="rpc_proxy.py:88",
    )

    new_rec = FailureRecord(
        nodeid="tests/test_valve.py::test_open",
        phase="call",
        exc_type="TimeoutError",
        exc_message="RPC valve_open to simulator:50099 timed out after 5000ms",
        top_frame="valve_proxy.py:30",
        traceback_excerpt="TimeoutError: RPC valve_open to simulator:50099 timed out after 5000ms",
    )
    clusters = cluster_failures([new_rec])
    similar = kb.retrieve_similar(clusters[0], top_k=2)

    assert len(similar) == 1
    assert similar[0].fingerprint == "fp_old12345"


def test_verify_evidence_rejects_hallucination():
    rec = FailureRecord(
        nodeid="tests/test_a.py::test_1",
        phase="call",
        exc_type="KeyError",
        exc_message="'chamber_state'",
        top_frame="client.py:12",
        traceback_excerpt="KeyError: 'chamber_state'",
    )
    assert verify_evidence("chamber_state", rec) is True
    assert verify_evidence("fabricated_nonexistent_log_line", rec) is False


def test_interactive_cli_correct_wizard(tmp_path, monkeypatch):
    from pytest_log_triage.cli import main as cli_main
    from pytest_log_triage.knowledge import save_last_run_index

    monkeypatch.chdir(tmp_path)
    rec = FailureRecord(
        nodeid="tests/test_chamber.py::test_status",
        phase="call",
        exc_type="KeyError",
        exc_message="'chamber_state'",
        top_frame="chamber_client.py:18",
        traceback_excerpt="KeyError: 'chamber_state'",
    )
    clusters = cluster_failures([rec])
    diagnoses, _, _, _ = diagnose_clusters(clusters, KnowledgeBase(tmp_path / "triage_kb.json"), MockLLMAnalyzer())
    save_last_run_index(clusters, diagnoses)

    answers = iter(
        [
            "1",  # pick cluster #1
            "",  # accept default previous AI diagnosis
            "上游 C++ 接口字段改名未同步 Python 代理",  # real root cause
            "KeyError 缺失字段属于接口契约漂移而非状态冲突",  # why wrong
            "3",  # contract_mismatch
            "同步更新 RPC 代理封装",  # fix suggestion
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))

    rc = cli_main(["correct"])
    assert rc == 0

    kb = KnowledgeBase(tmp_path / "triage_kb.json")
    entry = kb.lookup_exact(clusters[0].fingerprint)
    assert entry is not None
    assert entry.category == "contract_mismatch"
    assert "接口字段改名" in entry.root_cause
    assert "契约漂移" in entry.mistake_reason
