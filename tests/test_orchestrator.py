"""Integration tests for BaySyncOrchestrator and simulate.py."""

from pathlib import Path

from baysync.models import parse_time_to_minutes
from baysync.orchestrator import BaySyncOrchestrator
from baysync.store import StateStore
from simulate import DEFAULT_SCENARIO, run_simulation


def _make_orchestrator(tmp_path: Path) -> tuple[StateStore, BaySyncOrchestrator]:
    seed_path = Path(__file__).resolve().parent.parent / "data" / "seed_shop.json"
    store = StateStore(state_path=tmp_path / "shop_state.json", seed_path=seed_path)
    return store, BaySyncOrchestrator(store=store)


def test_end_to_end_propose_then_approve_flow(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    store, orch = _make_orchestrator(tmp_path)

    bundle = orch.propose_from_text(DEFAULT_SCENARIO, use_llm=True)
    assert bundle.violations == []
    assert bundle.intake_source == "offline_fallback"
    assert bundle.comms.source == "offline_fallback"

    # Nothing changes in active_plan before human approval!
    pre_approval = store.load()
    assert pre_approval.active_plan.plan_id == "plan-initial"
    assert pre_approval.proposed_plan is not None
    assert pre_approval.proposed_plan.plan_id == bundle.proposed_plan.plan_id
    assert pre_approval.proposed_plan.approved is False
    assert any(t.id == "Suresh" and t.available for t in pre_approval.technicians)

    # Approve and verify state commits cleanly.
    post_approval = orch.approve(approved_by="Manager")
    assert post_approval.active_plan.plan_id == bundle.proposed_plan.plan_id
    assert post_approval.active_plan.approved is True
    assert post_approval.proposed_plan is None
    assert any(t.id == "Suresh" and not t.available for t in post_approval.technicians)
    assert post_approval.parts[0].eta == "13:00"
    assert [c.action for c in post_approval.changelog] == ["proposed", "approved"]

    # Verify expected properties on committed plan.
    j4 = post_approval.active_plan.get_assignment("J4")
    j3 = post_approval.active_plan.get_assignment("J3")
    j6 = post_approval.active_plan.get_assignment("J6")
    assert j4 is not None and parse_time_to_minutes(j4.start_time) >= 13 * 60
    assert j3 is not None and j3.day_offset == 1 and j3.start_time == "09:30"
    assert j6 is not None and j6.technician_id == "Meena"


def test_simulate_cli_runs_cleanly(tmp_path: Path, capsys, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    state_file = tmp_path / "sim_state.json"
    run_simulation(approve=True, state_path=state_file, use_llm=False)

    out = capsys.readouterr().out
    assert "BaySync Disruption Simulation" in out
    assert "Hard rule violations: 0" in out
    assert "APPROVED ->" in out


def test_low_risk_auto_apply_vs_high_risk_gate(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    store, orch = _make_orchestrator(tmp_path)

    # Low-risk 15m part delay auto-applies when enabled.
    low_bundle = orch.propose_from_text(
        "At 09:15 clutch kit ETA moved to 11:15",
        use_llm=False,
        auto_apply_low_risk=True,
    )
    assert low_bundle.risk.risk_level == "low"
    assert low_bundle.risk.auto_applied is True
    state_after_low = store.load()
    assert state_after_low.proposed_plan is None
    assert state_after_low.active_plan.plan_id == low_bundle.proposed_plan.plan_id

    # High-risk disruption still pauses at the approval gate even with auto_apply_low_risk=True.
    store.reset_to_seed()
    high_bundle = orch.propose_from_text(
        DEFAULT_SCENARIO,
        use_llm=False,
        auto_apply_low_risk=True,
    )
    assert high_bundle.risk.risk_level == "high"
    assert high_bundle.risk.auto_applied is False
    state_after_high = store.load()
    assert state_after_high.proposed_plan is not None
    assert state_after_high.active_plan.plan_id == "plan-initial"


def test_select_alternative_and_approve(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    store, orch = _make_orchestrator(tmp_path)
    bundle = orch.propose_from_text(DEFAULT_SCENARIO, use_llm=False)
    assert len(bundle.alternatives) >= 2

    alt_id = bundle.alternatives[1].plan.plan_id
    switched = orch.select_alternative(alt_id)
    assert switched.proposed_plan is not None
    assert switched.proposed_plan.plan_id == alt_id

    committed = orch.approve(approved_by="Manager")
    assert committed.active_plan.plan_id == alt_id
    assert committed.alternative_plans == []
    assert any(t.id == "Suresh" and not t.available for t in committed.technicians)
