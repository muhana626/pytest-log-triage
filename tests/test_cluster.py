from pytest_log_triage.cluster import cluster_failures, normalize_text
from pytest_log_triage.models import FailureRecord


def test_normalize_text_strips_volatile_tokens():
    raw = "2026-11-26 22:45:01.123 RPC call to simulator:50123 timed out after 3000ms req=123e4567-e89b-12d3-a456-426614174000 ptr=0x7f8a01"
    norm = normalize_text(raw)
    assert "<TS>" in norm
    assert "simulator:<PORT>" in norm
    assert "<DUR>" in norm
    assert "<UUID>" in norm
    assert "<HEX>" in norm


def test_cluster_failures_merges_volatile_duplicates():
    records = [
        FailureRecord(
            nodeid=f"tests/test_motion.py::test_move_{i}",
            phase="call",
            exc_type="TimeoutError",
            exc_message=f"2026-11-26 10:00:0{i} RPC call to simulator:{50000 + i} timed out after {2000 + i}ms",
            top_frame="rpc_proxy.py:42",
            traceback_excerpt="TimeoutError...",
        )
        for i in range(5)
    ]
    records.append(
        FailureRecord(
            nodeid="tests/test_chamber.py::test_status",
            phase="call",
            exc_type="KeyError",
            exc_message="'chamber_state'",
            top_frame="chamber_client.py:18",
            traceback_excerpt="KeyError: 'chamber_state'",
        )
    )

    clusters = cluster_failures(records)
    assert len(clusters) == 2
    assert clusters[0].count == 5
    assert clusters[0].exc_type == "TimeoutError"
    assert clusters[0].top_frame == "rpc_proxy.py:42"
    assert clusters[1].count == 1
    assert clusters[1].exc_type == "KeyError"
