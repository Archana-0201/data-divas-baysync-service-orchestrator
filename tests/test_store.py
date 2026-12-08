"""Unit tests for StateStore and the human-in-the-loop approval gate."""

from pathlib import Path

import pytest

from baysync.models import Event, Plan, ScheduledJob
from baysync.store import StateStore


def _make_store(tmp_path: Path) -> StateStore:
    seed_path = Path(__file__).resolve().parent.parent / "data" / "seed_shop.json"
    return StateStore(state_path=tmp_path / "shop_state.json", seed_path=seed_path)


def test_load_initializes_from_seed_and_persists(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    state = store.load()
    assert state.active_plan.plan_id == "plan-initial"
    assert state.proposed_plan is None
    assert (tmp_path / "shop_state.json").exists()


def test_staging_proposal_does_not_alter_active_plan_or_resources(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    original = store.load()

    events = [
        Event(event_type="tech_absent", reported_at="09:15", technician_id="Suresh"),
        Event(event_type="part_delay", reported_at="09:15", part_id="clutch_kit", new_eta="13:00"),
    ]
    candidate = Plan(
        plan_id="plan-replan-1",
        assignments=[
            ScheduledJob(
                job_id="J1",
                bay_id="B1",
                technician_id="Arun",
                start_time="09:00",
                end_time="10:30",
            )
        ],
        approved=True,  # Store must force approved=False until human approves
    )

    staged_state = store.stage_proposal(candidate, events, "Proposed replan for Suresh + clutch")
    assert staged_state.active_plan.plan_id == original.active_plan.plan_id
    assert len(staged_state.active_plan.assignments) == 7
    assert staged_state.proposed_plan is not None
    assert staged_state.proposed_plan.approved is False
    assert any(t.id == "Suresh" and t.available for t in staged_state.technicians)
    assert staged_state.parts[0].eta == "11:00"
    assert staged_state.changelog[-1].action == "proposed"


def test_approve_commits_plan_and_updates_resources(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    events = [
        Event(event_type="tech_absent", reported_at="09:15", technician_id="Suresh"),
        Event(event_type="part_delay", reported_at="09:15", part_id="clutch_kit", new_eta="13:00"),
    ]
    candidate = Plan(
        plan_id="plan-replan-2",
        assignments=store.load().active_plan.assignments,
    )
    store.stage_proposal(candidate, events, "Candidate plan")

    approved_state = store.approve_proposal(approved_by="Asha")
    assert approved_state.active_plan.plan_id == "plan-replan-2"
    assert approved_state.active_plan.approved is True
    assert approved_state.proposed_plan is None
    assert any(t.id == "Suresh" and not t.available for t in approved_state.technicians)
    assert approved_state.parts[0].eta == "13:00"
    assert approved_state.changelog[-1].action == "approved"
    assert approved_state.changelog[-1].approved_by == "Asha"


def test_reject_clears_proposal_and_keeps_active_plan(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    events = [Event(event_type="tech_absent", reported_at="09:15", technician_id="Suresh")]
    candidate = Plan(plan_id="plan-replan-3", assignments=[])
    store.stage_proposal(candidate, events, "Candidate plan")

    rejected_state = store.reject_proposal(rejected_by="Asha", reason="Try manual override")
    assert rejected_state.active_plan.plan_id == "plan-initial"
    assert rejected_state.proposed_plan is None
    assert rejected_state.changelog[-1].action == "rejected"


def test_approve_without_proposal_raises(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    store.load()
    with pytest.raises(ValueError):
        store.approve_proposal()
