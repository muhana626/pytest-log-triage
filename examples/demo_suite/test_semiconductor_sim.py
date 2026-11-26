"""
Desensitized demo regression suite simulating semiconductor upper-computer + RPC + simulator failures.
Run with:
    pytest examples/demo_suite --triage --triage-mode=rule --triage-out=triage-report.md
"""

import pytest


# 10 failures sharing the same root cause: simulator RPC timeout on different ports/timestamps
@pytest.mark.parametrize("idx", range(10))
def test_arm_motion_rpc_timeout(idx):
    port = 50100 + idx
    elapsed = 3000 + idx * 15
    raise TimeoutError(
        f"2026-11-26 22:10:{10 + idx:02d} RPC move_arm to simulator:{port} timed out after {elapsed}ms"
    )


# 6 failures sharing the same root cause: C++ proxy response contract field renamed
@pytest.mark.parametrize("chamber_id", range(1, 7))
def test_chamber_status_contract_mismatch(chamber_id):
    resp = {"chamber_id": chamber_id, "vacuum_pa": 0.01}
    _ = resp["chamber_state"]


# 5 failures sharing the same root cause: simulator left in ALARM state
@pytest.mark.parametrize("recipe_id", [101, 102, 103, 104, 105])
def test_recipe_start_state_conflict(recipe_id):
    raise RuntimeError(f"Illegal state transition for recipe={recipe_id}: simulator is in ALARM state")


# 3 failures: business logic assertion mismatch
@pytest.mark.parametrize("target_pos", [10, 20, 30])
def test_wafer_alignment_precision(target_pos):
    actual = target_pos + 5
    assert actual == target_pos, f"alignment drift expected={target_pos}, actual={actual}"
