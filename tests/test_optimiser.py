"""Unit tests for feasible options and the OR-Tools CP-SAT optimiser."""

from pathlib import Path

from baysync.models import Event, parse_time_to_minutes
from baysync.optimiser import solve_schedule, solve_schedule_alternatives, validate_plan
from baysync.options import compute_job_options
from baysync.store import StateStore


def _load_seed(tmp_path: Path):
    seed_path = Path(__file__).resolve().parent.parent / "data" / "seed_shop.json"
    return StateStore(state_path=tmp_path / "shop_state.json", seed_path=seed_path).load()


def test_options_reflect_disruption(tmp_path: Path) -> None:
    state = _load_seed(tmp_path)
    events = [
        Event(event_type="tech_absent", reported_at="09:15", technician_id="Suresh"),
        Event(
            event_type="part_delay",
            reported_at="09:15",
            part_id="clutch_kit",
            new_eta="13:00",
        ),
    ]

    _, opts = compute_job_options(state, events, reported_at="09:15")
    assert opts["J1"].is_locked is True
    assert opts["J2"].is_locked is True
    assert opts["J3"].can_run_today is False
    assert opts["J3"].feasible_technician_ids == []
    assert opts["J4"].earliest_start_minutes == parse_time_to_minutes("13:00")
    assert opts["J6"].feasible_technician_ids == ["Meena"]
    assert set(opts["J6"].feasible_bay_ids) == {"B1", "B2", "B3"}


def test_cpsat_scenario_meets_all_expected_outcomes(tmp_path: Path) -> None:
    state = _load_seed(tmp_path)
    events = [
        Event(event_type="tech_absent", reported_at="09:15", technician_id="Suresh"),
        Event(
            event_type="part_delay",
            reported_at="09:15",
            part_id="clutch_kit",
            new_eta="13:00",
        ),
    ]

    plan = solve_schedule(state, events, reported_at="09:15")
    assert plan.approved is False

    # Zero hard-rule violations
    violations = validate_plan(state, plan, events)
    assert violations == []

    today = [a for a in plan.assignments if a.day_offset == 0]
    tomorrow = [a for a in plan.assignments if a.day_offset == 1]
    assert len(today) == 6
    assert len(tomorrow) == 1

    bays_by_id = {b.id: b for b in state.bays}

    # J6 reassigned to Meena on a lift bay
    j6 = plan.get_assignment("J6")
    assert j6 is not None
    assert j6.day_offset == 0
    assert j6.technician_id == "Meena"
    assert bays_by_id[j6.bay_id].bay_type == "lift"

    # J7 pulled forward from its original 13:30 start
    orig_j7 = state.active_plan.get_assignment("J7")
    j7 = plan.get_assignment("J7")
    assert orig_j7 is not None and j7 is not None
    assert j7.day_offset == 0
    assert parse_time_to_minutes(j7.start_time) < parse_time_to_minutes(orig_j7.start_time)

    # J4 not before 13:00
    j4 = plan.get_assignment("J4")
    assert j4 is not None
    assert j4.day_offset == 0
    assert parse_time_to_minutes(j4.start_time) >= parse_time_to_minutes("13:00")

    # J3 deferred to tomorrow 09:30
    j3 = plan.get_assignment("J3")
    assert j3 is not None
    assert j3.day_offset == 1
    assert j3.status == "deferred"
    assert j3.start_time == "09:30"


def test_solve_schedule_alternatives_returns_distinct_valid_plans(tmp_path: Path) -> None:
    state = _load_seed(tmp_path)
    events = [
        Event(event_type="tech_absent", reported_at="09:15", technician_id="Suresh"),
        Event(
            event_type="part_delay",
            reported_at="09:15",
            part_id="clutch_kit",
            new_eta="13:00",
        ),
    ]

    alternatives = solve_schedule_alternatives(state, events, reported_at="09:15")
    assert 2 <= len(alternatives) <= 3
    plan_ids = {alt.plan.plan_id for alt in alternatives}
    assert len(plan_ids) == len(alternatives)

    for alt in alternatives:
        assert validate_plan(state, alt.plan, events) == []
        assert alt.metrics.today_completed >= 1
        assert alt.metrics.solve_time_ms >= 0.0
