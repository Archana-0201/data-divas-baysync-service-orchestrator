"""LLM-powered manager & customer communications agent with offline fallback."""

from __future__ import annotations

from typing import Literal

from google import genai
from google.genai import types
from pydantic import BaseModel

from baysync.intake import get_gemini_client
from baysync.models import Event, Plan, RippleImpact, ShopState


class ScheduleDiff(BaseModel):
    """Exact deterministic difference between active and proposed plans for one job."""

    job_id: str
    job_name: str
    old_slot: str
    new_slot: str
    change_kind: Literal["unchanged", "reassigned", "pulled_forward", "delayed", "deferred", "added"]


class CommsDraft(BaseModel):
    """Drafted manager summary, customer updates, and technician dispatch notices."""

    manager_summary: str
    customer_messages: dict[str, str]
    technician_messages: dict[str, str] = {}
    source: Literal["gemini", "offline_fallback"]


class _CommsPayload(BaseModel):
    manager_summary: str
    customer_messages: dict[str, str]
    technician_messages: dict[str, str] = {}


def compute_schedule_diffs(state: ShopState, proposed_plan: Plan) -> list[ScheduleDiff]:
    """Compute exact before/after diffs between the active plan and *proposed_plan*."""
    jobs_by_id = {j.id: j for j in state.jobs}
    old_by_id = {a.job_id: a for a in state.active_plan.assignments}
    new_by_id = {a.job_id: a for a in proposed_plan.assignments}

    diffs: list[ScheduleDiff] = []
    for job_id, new_a in new_by_id.items():
        job = jobs_by_id.get(job_id)
        job_name = job.name if job else job_id
        new_day = "Tomorrow" if new_a.day_offset > 0 else "Today"
        new_str = f"{new_day} {new_a.start_time}-{new_a.end_time} ({new_a.bay_id}, {new_a.technician_id})"

        old_a = old_by_id.get(job_id)
        if old_a is None:
            diffs.append(
                ScheduleDiff(
                    job_id=job_id,
                    job_name=job_name,
                    old_slot="Unscheduled",
                    new_slot=new_str,
                    change_kind="added",
                )
            )
            continue

        old_day = "Tomorrow" if old_a.day_offset > 0 else "Today"
        old_str = f"{old_day} {old_a.start_time}-{old_a.end_time} ({old_a.bay_id}, {old_a.technician_id})"

        if new_a.day_offset > old_a.day_offset or new_a.status == "deferred":
            kind: Literal["unchanged", "reassigned", "pulled_forward", "delayed", "deferred", "added"] = "deferred"
        elif new_a.start_time < old_a.start_time:
            kind = "pulled_forward"
        elif new_a.start_time > old_a.start_time:
            kind = "delayed"
        elif new_a.bay_id != old_a.bay_id or new_a.technician_id != old_a.technician_id:
            kind = "reassigned"
        else:
            kind = "unchanged"

        diffs.append(
            ScheduleDiff(
                job_id=job_id,
                job_name=job_name,
                old_slot=old_str,
                new_slot=new_str,
                change_kind=kind,
            )
        )
    return diffs


def draft_communications(
    state: ShopState,
    events: list[Event],
    impacts: list[RippleImpact],
    proposed_plan: Plan,
    use_llm: bool = True,
) -> CommsDraft:
    """Draft manager summary and customer notifications from solver outputs.

    The LLM never alters schedule times or assignments; it only phrases the
    deterministic diffs into clear messages.
    """
    diffs = compute_schedule_diffs(state, proposed_plan)

    if use_llm:
        client_pair = get_gemini_client()
        if client_pair is not None:
            client, model_name = client_pair
            try:
                payload = _draft_with_gemini(client, model_name, events, impacts, diffs)
                return CommsDraft(
                    manager_summary=payload.manager_summary,
                    customer_messages=payload.customer_messages,
                    technician_messages=payload.technician_messages,
                    source="gemini",
                )
            except Exception:
                pass

    return _offline_draft_comms(state, events, impacts, diffs, proposed_plan)


def _draft_with_gemini(
    client: genai.Client,
    model_name: str,
    events: list[Event],
    impacts: list[RippleImpact],
    diffs: list[ScheduleDiff],
) -> _CommsPayload:
    changed = [d for d in diffs if d.change_kind != "unchanged"]
    prompt = (
        "You are writing concise operational communications for an automotive service centre.\n"
        "Use ONLY the exact times, bays, technicians, and statuses below. Do NOT invent changes.\n"
        f"Events: {[e.model_dump(exclude_none=True) for e in events]}\n"
        f"Impacts: {[i.model_dump() for i in impacts]}\n"
        f"Schedule changes: {[d.model_dump() for d in changed]}\n"
        "Return JSON with:\n"
        "- manager_summary: 2-3 sentence summary awaiting manager approval.\n"
        "- customer_messages: mapping of job_id -> polite 1-2 sentence customer SMS for changed jobs.\n"
        "- technician_messages: mapping of technician_id -> concise 1-2 sentence dispatch notice for affected technicians."
    )
    response = client.models.generate_content(
        model=model_name,
        contents=prompt,
        config=types.GenerateContentConfig(
            temperature=0.2,
            response_mime_type="application/json",
            response_schema=_CommsPayload,
        ),
    )
    if not response.text:
        raise ValueError("Empty Gemini response")
    return _CommsPayload.model_validate_json(response.text)


def _offline_draft_comms(
    state: ShopState,
    events: list[Event],
    impacts: list[RippleImpact],
    diffs: list[ScheduleDiff],
    proposed_plan: Plan,
) -> CommsDraft:
    today_count = sum(1 for a in proposed_plan.assignments if a.day_offset == 0)
    total_count = len(proposed_plan.assignments)
    changed = [d for d in diffs if d.change_kind != "unchanged"]

    event_summary = ", ".join(
        ev.description or ev.event_type for ev in events
    ) or "workshop disruption"
    top_impacts = ", ".join(f"{i.job_id} ({i.severity})" for i in impacts[:3]) or "none"

    deferred_ids = [d.job_id for d in changed if d.change_kind == "deferred"]
    deferred_note = (
        f" Deferred to tomorrow: {', '.join(deferred_ids)}."
        if deferred_ids
        else " All jobs fit today."
    )

    manager_summary = (
        f"Disruption: {event_summary}. Top impacted jobs: {top_impacts}. "
        f"Proposed CP-SAT plan completes {today_count}/{total_count} jobs today "
        f"with {len(changed)} schedule adjustments.{deferred_note} "
        "Awaiting Service Manager approval before committing."
    )

    customer_messages: dict[str, str] = {}
    for diff in changed:
        slot = proposed_plan.get_assignment(diff.job_id)
        if slot is None:
            continue
        if diff.change_kind == "deferred":
            customer_messages[diff.job_id] = (
                f"Update on {diff.job_name} ({diff.job_id}): Due to technician availability today, "
                f"we have rescheduled your service for tomorrow at {slot.start_time} "
                f"on {slot.bay_id} with {slot.technician_id}. Please let us know if you need adjustments."
            )
        elif diff.change_kind == "pulled_forward":
            customer_messages[diff.job_id] = (
                f"Good news on {diff.job_name} ({diff.job_id}): An earlier bay opened up, "
                f"so your vehicle is now scheduled today {slot.start_time}-{slot.end_time} "
                f"with {slot.technician_id}."
            )
        else:
            customer_messages[diff.job_id] = (
                f"Schedule update for {diff.job_name} ({diff.job_id}): Your service is confirmed "
                f"today {slot.start_time}-{slot.end_time} on {slot.bay_id} with {slot.technician_id}."
            )

    technician_messages = _build_technician_notices(state, events, diffs, proposed_plan)

    return CommsDraft(
        manager_summary=manager_summary,
        customer_messages=customer_messages,
        technician_messages=technician_messages,
        source="offline_fallback",
    )


def _build_technician_notices(
    state: ShopState,
    events: list[Event],
    diffs: list[ScheduleDiff],
    proposed_plan: Plan,
) -> dict[str, str]:
    """Generate concise per-technician dispatch updates for affected technicians."""
    changed_job_ids = {d.job_id for d in diffs if d.change_kind != "unchanged"}
    old_by_job = {a.job_id: a for a in state.active_plan.assignments}
    absent_techs = {
        ev.technician_id.lower()
        for ev in events
        if ev.event_type == "tech_absent" and ev.technician_id
    }

    affected_techs: set[str] = set()
    for jid in changed_job_ids:
        if jid in old_by_job:
            affected_techs.add(old_by_job[jid].technician_id)
        new_a = proposed_plan.get_assignment(jid)
        if new_a is not None:
            affected_techs.add(new_a.technician_id)
    for tech in state.technicians:
        if tech.id.lower() in absent_techs:
            affected_techs.add(tech.id)

    notices: dict[str, str] = {}
    for tech_id in sorted(affected_techs):
        if tech_id.lower() in absent_techs:
            deferred = [
                a
                for a in proposed_plan.assignments
                if a.technician_id == tech_id and a.day_offset > 0
            ]
            if deferred:
                jobs_str = ", ".join(
                    f"{a.job_id} ({a.start_time}-{a.end_time}, {a.bay_id})" for a in deferred
                )
                notices[tech_id] = (
                    f"Marked absent today. Deferred jobs queued for tomorrow: {jobs_str}."
                )
            else:
                notices[tech_id] = "Marked absent today; all remaining jobs reassigned."
            continue

        today_jobs = [
            a
            for a in proposed_plan.assignments
            if a.technician_id == tech_id and a.day_offset == 0
        ]
        if today_jobs:
            lineup = ", ".join(
                f"{a.job_id} {a.start_time}-{a.end_time} ({a.bay_id})" for a in today_jobs
            )
            notices[tech_id] = f"Updated lineup today: {lineup}."
        else:
            notices[tech_id] = "No active jobs assigned for the remainder of today."

    return notices
