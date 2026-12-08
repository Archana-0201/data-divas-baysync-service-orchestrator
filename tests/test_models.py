"""Unit tests for Pydantic models and the seed workshop scenario."""

import json
from pathlib import Path

import pytest

from baysync.models import (
    Event,
    Job,
    ScheduledJob,
    ShopState,
    minutes_to_time,
    parse_time_to_minutes,
)

SEED_PATH = Path(__file__).resolve().parent.parent / "data" / "seed_shop.json"


def test_time_helpers_round_trip() -> None:
    assert parse_time_to_minutes("09:15") == 555
    assert minutes_to_time(555) == "09:15"
    with pytest.raises(ValueError):
        parse_time_to_minutes("25:00")


def test_seed_data_loads_and_matches_scenario() -> None:
    raw = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    state = ShopState.model_validate(raw)

    assert state.shift_start == "09:00"
    assert state.shift_end == "16:00"
    assert [b.id for b in state.bays] == ["B1", "B2", "B3"]
    assert [t.id for t in state.technicians] == ["Arun", "Meena", "Suresh"]
    assert [j.id for j in state.jobs] == ["J1", "J2", "J3", "J4", "J5", "J6", "J7"]

    jobs_by_id = {j.id: j for j in state.jobs}
    assert jobs_by_id["J4"].priority == 3
    assert jobs_by_id["J4"].promised_deadline == "16:00"
    assert jobs_by_id["J4"].required_part_id == "clutch_kit"
    assert jobs_by_id["J6"].priority == 3
    assert jobs_by_id["J6"].promised_deadline == "16:00"
    assert jobs_by_id["J6"].bay_type == "any"

    assert state.parts[0].eta == "11:00"
    assert state.active_plan.approved is True
    assert len(state.active_plan.assignments) == 7

    # Check initial assignments match specification
    j4_slot = state.active_plan.get_assignment("J4")
    assert j4_slot is not None
    assert (j4_slot.bay_id, j4_slot.technician_id, j4_slot.start_time) == ("B1", "Arun", "11:00")


def test_scheduled_job_rejects_invalid_interval() -> None:
    with pytest.raises(ValueError):
        ScheduledJob(
            job_id="J1",
            bay_id="B1",
            technician_id="Arun",
            start_time="10:30",
            end_time="09:00",
        )


def test_event_and_job_validation() -> None:
    ev = Event(event_type="part_delay", reported_at="09:15", part_id="clutch_kit", new_eta="13:00")
    assert ev.new_eta == "13:00"

    with pytest.raises(ValueError):
        Job(
            id="J8",
            name="Bad",
            bay_type="lift",
            required_skill="oil",
            duration_minutes=0,
            priority=2,
            promised_deadline="15:00",
        )
