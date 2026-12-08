"""Compute feasible technician, bay, and part-availability options per job."""

from __future__ import annotations

from pydantic import BaseModel

from baysync.models import (
    Bay,
    Event,
    Job,
    Part,
    ScheduledJob,
    ShopState,
    Technician,
    minutes_to_time,
    parse_time_to_minutes,
)
from baysync.store import apply_events_to_state


class JobOptions(BaseModel):
    """Feasible resources and earliest start window for a single job."""

    job_id: str
    feasible_technician_ids: list[str]
    feasible_bay_ids: list[str]
    earliest_start_minutes: int
    earliest_part_time: str
    can_run_today: bool
    is_locked: bool = False
    locked_assignment: ScheduledJob | None = None
    reason_if_blocked: str = ""


def _bay_matches(bay: Bay, required_bay_type: str) -> bool:
    return required_bay_type == "any" or bay.bay_type == required_bay_type


def _is_job_locked(
    job: Job,
    slot: ScheduledJob | None,
    reported_at_min: int,
    tech_by_id: dict[str, Technician],
    part_ready_min: int,
    part_available_today: bool,
) -> bool:
    """Return True if a job is already underway at *reported_at_min* and still valid."""
    if slot is None or slot.day_offset != 0:
        return False
    planned_start = parse_time_to_minutes(slot.start_time)
    if planned_start >= reported_at_min:
        return False
    tech = tech_by_id.get(slot.technician_id)
    if tech is None or not tech.available or not tech.has_skill(job.required_skill):
        return False
    if not part_available_today or part_ready_min > planned_start:
        return False
    return True


def compute_job_options(
    state: ShopState,
    events: list[Event],
    reported_at: str | None = None,
    shift_end_override: str | None = None,
) -> tuple[ShopState, dict[str, JobOptions]]:
    """Evaluate feasible technicians, bays, and part ETAs after applying *events*.

    Returns the post-event working ``ShopState`` (a copy, never mutating disk)
    and a mapping of ``job_id -> JobOptions``.
    """
    working_state = apply_events_to_state(state, events)
    if shift_end_override is not None:
        working_state.shift_end = shift_end_override
    if reported_at is None:
        reported_at = events[-1].reported_at if events else working_state.shift_start

    reported_at_min = parse_time_to_minutes(reported_at)
    shift_start_min = parse_time_to_minutes(working_state.shift_start)
    shift_end_min = parse_time_to_minutes(working_state.shift_end)

    tech_by_id = {t.id: t for t in working_state.technicians}
    parts_by_id: dict[str, Part] = {p.id: p for p in working_state.parts}
    slots_by_job = {
        a.job_id: a for a in working_state.active_plan.assignments if a.day_offset == 0
    }

    options: dict[str, JobOptions] = {}
    for job in working_state.jobs:
        feasible_techs = [
            t.id
            for t in working_state.technicians
            if t.available and t.has_skill(job.required_skill)
        ]
        feasible_bays = [
            b.id for b in working_state.bays if _bay_matches(b, job.bay_type)
        ]

        part_ready_min = shift_start_min
        part_available_today = True
        if job.required_part_id:
            part = parts_by_id.get(job.required_part_id)
            if part is not None:
                part_ready_min = max(shift_start_min, parse_time_to_minutes(part.eta))
                part_available_today = part.available_today

        slot = slots_by_job.get(job.id)
        locked = _is_job_locked(
            job, slot, reported_at_min, tech_by_id, part_ready_min, part_available_today
        )

        if locked and slot is not None:
            locked_copy = slot.model_copy(deep=True)
            locked_copy.status = "in_progress"
            earliest_min = parse_time_to_minutes(slot.start_time)
            options[job.id] = JobOptions(
                job_id=job.id,
                feasible_technician_ids=[slot.technician_id],
                feasible_bay_ids=[slot.bay_id],
                earliest_start_minutes=earliest_min,
                earliest_part_time=minutes_to_time(part_ready_min),
                can_run_today=True,
                is_locked=True,
                locked_assignment=locked_copy,
            )
            continue

        earliest_min = max(shift_start_min, reported_at_min, part_ready_min)
        blocked_reasons: list[str] = []
        if not feasible_techs:
            blocked_reasons.append(f"No available technician with skill '{job.required_skill}'")
        if not feasible_bays:
            blocked_reasons.append(f"No bay matching type '{job.bay_type}'")
        if not part_available_today:
            blocked_reasons.append(f"Required part '{job.required_part_id}' unavailable today")
        if earliest_min + job.duration_minutes > shift_end_min:
            blocked_reasons.append("Not enough shift time left before closing")

        can_run = (
            bool(feasible_techs)
            and bool(feasible_bays)
            and part_available_today
            and (earliest_min + job.duration_minutes <= shift_end_min)
        )

        options[job.id] = JobOptions(
            job_id=job.id,
            feasible_technician_ids=feasible_techs,
            feasible_bay_ids=feasible_bays,
            earliest_start_minutes=earliest_min,
            earliest_part_time=minutes_to_time(part_ready_min),
            can_run_today=can_run,
            is_locked=False,
            reason_if_blocked="; ".join(blocked_reasons),
        )

    return working_state, options
