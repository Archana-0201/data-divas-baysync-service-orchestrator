"""OR-Tools CP-SAT constraint solver for BaySync rescheduling."""

from __future__ import annotations

from time import perf_counter
from uuid import uuid4

from ortools.sat.python import cp_model

from baysync.models import (
    Event,
    Plan,
    PlanAlternative,
    PlanMetrics,
    ScheduledJob,
    ShopState,
    minutes_to_time,
    parse_time_to_minutes,
)
from baysync.options import JobOptions, compute_job_options


def _plan_signature(plan: Plan) -> tuple[tuple[str, str, str, str, str, int], ...]:
    return tuple(
        sorted(
            (a.job_id, a.bay_id, a.technician_id, a.start_time, a.end_time, a.day_offset)
            for a in plan.assignments
        )
    )


def compute_plan_metrics(
    state: ShopState,
    plan: Plan,
    solve_time_ms: float = 0.0,
) -> PlanMetrics:
    """Compute operational KPIs for *plan* relative to *state*."""
    jobs_by_id = {j.id: j for j in state.jobs}
    orig_by_id = {a.job_id: a for a in state.active_plan.assignments}
    shift_start_min = parse_time_to_minutes(state.shift_start)
    base_shift_end_min = parse_time_to_minutes(state.shift_end)
    shift_len = max(0, base_shift_end_min - shift_start_min)

    today_slots = [a for a in plan.assignments if a.day_offset == 0]
    deferred_slots = [a for a in plan.assignments if a.day_offset > 0 or a.status == "deferred"]

    busy_by_bay: dict[str, int] = {b.id: 0 for b in state.bays}
    overtime_minutes = 0
    tardy_minutes = 0
    moves_count = 0

    for slot in today_slots:
        s_min = parse_time_to_minutes(slot.start_time)
        e_min = parse_time_to_minutes(slot.end_time)
        in_shift_busy = max(0, min(e_min, base_shift_end_min) - max(s_min, shift_start_min))
        if slot.bay_id in busy_by_bay:
            busy_by_bay[slot.bay_id] += in_shift_busy
        overtime_minutes += max(0, e_min - base_shift_end_min)
        job = jobs_by_id.get(slot.job_id)
        if job is not None:
            deadline_min = parse_time_to_minutes(job.promised_deadline)
            tardy_minutes += max(0, e_min - deadline_min)

    for slot in plan.assignments:
        orig = orig_by_id.get(slot.job_id)
        if orig is None or (
            orig.day_offset != slot.day_offset
            or orig.bay_id != slot.bay_id
            or orig.technician_id != slot.technician_id
            or orig.start_time != slot.start_time
        ):
            moves_count += 1

    idle_bay_minutes = sum(max(0, shift_len - busy) for busy in busy_by_bay.values())
    total_jobs = len(plan.assignments)
    today_completed = len(today_slots)
    completion_pct = round((today_completed / total_jobs) * 100.0, 1) if total_jobs else 100.0

    return PlanMetrics(
        today_completed=today_completed,
        total_jobs=total_jobs,
        completion_pct=completion_pct,
        deferred_count=len(deferred_slots),
        moves_count=moves_count,
        idle_bay_minutes=idle_bay_minutes,
        overtime_minutes=overtime_minutes,
        tardy_minutes=tardy_minutes,
        solve_time_ms=round(solve_time_ms, 2),
    )


def solve_schedule(
    state: ShopState,
    events: list[Event],
    reported_at: str | None = None,
    tomorrow_start: str = "09:30",
) -> Plan:
    """Compute an optimal, constraint-valid schedule using OR-Tools CP-SAT.

    Jobs that cannot fit into today's remaining shift or lack an available
    skilled technician today are deferred to tomorrow starting at ``tomorrow_start``.
    """
    return _solve_variant(
        state=state,
        events=events,
        reported_at=reported_at,
        tomorrow_start=tomorrow_start,
    )


def solve_schedule_alternatives(
    state: ShopState,
    events: list[Event],
    reported_at: str | None = None,
    tomorrow_start: str = "09:30",
    max_alternatives: int = 3,
) -> list[PlanAlternative]:
    """Generate the recommended schedule plus up to two distinct CP-SAT alternatives."""
    base_shift_end_min = parse_time_to_minutes(state.shift_end)
    overtime_end = minutes_to_time(base_shift_end_min + 90)

    profiles: list[tuple[str, str, dict[str, object]]] = [
        (
            "Recommended (Optimal)",
            "Balanced CP-SAT schedule maximizing same-day completion, deadline adherence, and bay utilization within shift hours.",
            {"move_weight": 1, "shift_end_override": None, "overtime_penalty": 0},
        ),
        (
            "Minimal Disruption",
            "Prioritizes keeping existing technician, bay, and time-slot commitments wherever feasible.",
            {"move_weight": 40, "shift_end_override": None, "overtime_penalty": 0},
        ),
        (
            f"Overtime Extension (to {overtime_end})",
            f"Allows controlled shift extension up to {overtime_end} when needed to fit extra jobs same-day.",
            {"move_weight": 1, "shift_end_override": overtime_end, "overtime_penalty": 400},
        ),
    ]

    results: list[PlanAlternative] = []
    seen_sigs: set[tuple[tuple[str, str, str, str, str, int], ...]] = set()
    excluded_today_sets: list[list[tuple[str, str, str, int]]] = []

    for label, desc, kwargs in profiles:
        if len(results) >= max_alternatives:
            break
        t0 = perf_counter()
        try:
            plan = _solve_variant(
                state=state,
                events=events,
                reported_at=reported_at,
                tomorrow_start=tomorrow_start,
                **kwargs,  # type: ignore[arg-type]
            )
        except RuntimeError:
            continue
        elapsed_ms = (perf_counter() - t0) * 1000.0
        sig = _plan_signature(plan)
        if sig in seen_sigs:
            continue
        seen_sigs.add(sig)
        excluded_today_sets.append(
            [
                (a.job_id, a.bay_id, a.technician_id, parse_time_to_minutes(a.start_time))
                for a in plan.assignments
                if a.day_offset == 0
            ]
        )
        results.append(
            PlanAlternative(
                label=label,
                description=desc,
                plan=plan,
                metrics=compute_plan_metrics(state, plan, solve_time_ms=elapsed_ms),
            )
        )

    # If profile variants collapsed to fewer than max_alternatives, ask CP-SAT for next-best distinct schedules.
    alt_idx = 1
    while len(results) < max_alternatives:
        t0 = perf_counter()
        try:
            plan = _solve_variant(
                state=state,
                events=events,
                reported_at=reported_at,
                tomorrow_start=tomorrow_start,
                excluded_today_sets=excluded_today_sets,
            )
        except RuntimeError:
            break
        elapsed_ms = (perf_counter() - t0) * 1000.0
        sig = _plan_signature(plan)
        if sig in seen_sigs:
            break
        seen_sigs.add(sig)
        excluded_today_sets.append(
            [
                (a.job_id, a.bay_id, a.technician_id, parse_time_to_minutes(a.start_time))
                for a in plan.assignments
                if a.day_offset == 0
            ]
        )
        results.append(
            PlanAlternative(
                label=f"Alternative {alt_idx}",
                description="Next-best valid CP-SAT schedule offering an alternate bay/slot trade-off.",
                plan=plan,
                metrics=compute_plan_metrics(state, plan, solve_time_ms=elapsed_ms),
            )
        )
        alt_idx += 1

    return results


def _solve_variant(
    state: ShopState,
    events: list[Event],
    reported_at: str | None = None,
    tomorrow_start: str = "09:30",
    move_weight: int = 1,
    shift_end_override: str | None = None,
    overtime_penalty: int = 0,
    excluded_today_sets: list[list[tuple[str, str, str, int]]] | None = None,
) -> Plan:
    """Internal parameterized CP-SAT solver used for primary and alternative plans."""
    working_state, options_by_job = compute_job_options(
        state, events, reported_at, shift_end_override=shift_end_override
    )
    shift_start_min = parse_time_to_minutes(working_state.shift_start)
    shift_end_min = parse_time_to_minutes(working_state.shift_end)
    base_shift_end_min = parse_time_to_minutes(state.shift_end)

    model = cp_model.CpModel()
    bay_intervals: dict[str, list[cp_model.IntervalVar]] = {
        b.id: [] for b in working_state.bays
    }
    tech_intervals: dict[str, list[cp_model.IntervalVar]] = {
        t.id: [] for t in working_state.technicians if t.available
    }

    original_slots = {
        a.job_id: a for a in state.active_plan.assignments if a.day_offset == 0
    }
    bays_by_id = {b.id: b for b in working_state.bays}

    run_today_vars: dict[str, cp_model.IntVar] = {}
    start_vars: dict[str, cp_model.IntVar] = {}
    end_vars: dict[str, cp_model.IntVar] = {}
    choice_vars: dict[tuple[str, str, str], cp_model.IntVar] = {}
    objective_terms: list[cp_model.LinearExpr] = []

    for job in working_state.jobs:
        opt = options_by_job[job.id]
        run_today = model.NewBoolVar(f"run_{job.id}")
        run_today_vars[job.id] = run_today

        if opt.is_locked and opt.locked_assignment is not None:
            slot = opt.locked_assignment
            s_min = parse_time_to_minutes(slot.start_time)
            e_min = parse_time_to_minutes(slot.end_time)
            model.Add(run_today == 1)
            s_var = model.NewConstant(s_min)
            e_var = model.NewConstant(e_min)
            start_vars[job.id] = s_var
            end_vars[job.id] = e_var

            interval = model.NewFixedSizeIntervalVar(
                s_min, e_min - s_min, f"locked_{job.id}"
            )
            bay_intervals[slot.bay_id].append(interval)
            tech_intervals[slot.technician_id].append(interval)
            continue

        if not opt.can_run_today:
            model.Add(run_today == 0)
            continue

        latest_start = shift_end_min - job.duration_minutes
        s_var = model.NewIntVar(opt.earliest_start_minutes, latest_start, f"start_{job.id}")
        e_var = model.NewIntVar(
            opt.earliest_start_minutes + job.duration_minutes,
            shift_end_min,
            f"end_{job.id}",
        )
        model.Add(e_var == s_var + job.duration_minutes).OnlyEnforceIf(run_today)
        start_vars[job.id] = s_var
        end_vars[job.id] = e_var

        job_choices: list[cp_model.IntVar] = []
        orig = original_slots.get(job.id)
        for bay_id in opt.feasible_bay_ids:
            for tech_id in opt.feasible_technician_ids:
                choice = model.NewBoolVar(f"assign_{job.id}_{bay_id}_{tech_id}")
                choice_vars[(job.id, bay_id, tech_id)] = choice
                job_choices.append(choice)

                bay_iv = model.NewOptionalIntervalVar(
                    s_var, job.duration_minutes, e_var, choice, f"bay_{job.id}_{bay_id}_{tech_id}"
                )
                tech_iv = model.NewOptionalIntervalVar(
                    s_var, job.duration_minutes, e_var, choice, f"tech_{job.id}_{bay_id}_{tech_id}"
                )
                bay_intervals[bay_id].append(bay_iv)
                tech_intervals[tech_id].append(tech_iv)

                # Reserve specialized rig bays for rig jobs unless no lift bay is free.
                if job.bay_type == "any" and bays_by_id[bay_id].bay_type == "rig":
                    objective_terms.append(-150 * choice)

                # Mild preference (or strong preference for Minimal Disruption) to preserve original bay/tech.
                if orig is not None:
                    if orig.bay_id != bay_id:
                        objective_terms.append((-40 * move_weight) * choice)
                    if orig.technician_id != tech_id:
                        objective_terms.append((-60 * move_weight) * choice)

        # Pick exactly one (bay, tech) pair if and only if the job runs today.
        model.Add(sum(job_choices) == run_today)

        # Reward running today, weighted by priority.
        objective_terms.append((100_000 + job.priority * 20_000) * run_today)

        # Penalize tardiness past customer promised deadline.
        deadline_min = parse_time_to_minutes(job.promised_deadline)
        tardiness = model.NewIntVar(0, shift_end_min, f"tardy_{job.id}")
        model.Add(tardiness >= e_var - deadline_min).OnlyEnforceIf(run_today)
        model.Add(tardiness == 0).OnlyEnforceIf(run_today.Not())
        objective_terms.append(-(job.priority * 500) * tardiness)

        # Penalize overtime past regular shift_end when shift_end_override is enabled.
        if overtime_penalty > 0 and shift_end_min > base_shift_end_min:
            ot_var = model.NewIntVar(0, shift_end_min - base_shift_end_min, f"ot_{job.id}")
            model.Add(ot_var >= e_var - base_shift_end_min).OnlyEnforceIf(run_today)
            model.Add(ot_var == 0).OnlyEnforceIf(run_today.Not())
            objective_terms.append(-overtime_penalty * ot_var)

        # Preserve original start time when move_weight > 1, otherwise work-conserving early bias.
        if move_weight > 1 and orig is not None:
            orig_s = parse_time_to_minutes(orig.start_time)
            shift_delta = model.NewIntVar(0, shift_end_min, f"delta_{job.id}")
            model.Add(shift_delta >= s_var - orig_s).OnlyEnforceIf(run_today)
            model.Add(shift_delta >= orig_s - s_var).OnlyEnforceIf(run_today)
            model.Add(shift_delta == 0).OnlyEnforceIf(run_today.Not())
            objective_terms.append(-(15 * move_weight) * shift_delta)
        else:
            # Work-conserving bias: start as early as feasible (pulls J7 forward into freed gaps).
            objective_terms.append(-10 * (s_var - shift_start_min))

    for intervals in bay_intervals.values():
        if len(intervals) > 1:
            model.AddNoOverlap(intervals)

    for intervals in tech_intervals.values():
        if len(intervals) > 1:
            model.AddNoOverlap(intervals)

    # Exclude previously found today-assignments when generating distinct alternatives.
    if excluded_today_sets:
        for idx, prev_set in enumerate(excluded_today_sets):
            diff_lits: list[cp_model.BoolVar] = []
            for job_id, bay_id, tech_id, s_val in prev_set:
                c_var = choice_vars.get((job_id, bay_id, tech_id))
                s_var = start_vars.get(job_id)
                if c_var is None or s_var is None:
                    continue
                same_slot = model.NewBoolVar(f"same_{idx}_{job_id}")
                same_start = model.NewBoolVar(f"same_s_{idx}_{job_id}")
                model.Add(s_var == s_val).OnlyEnforceIf(same_start)
                model.Add(s_var != s_val).OnlyEnforceIf(same_start.Not())
                model.AddBoolAnd([c_var, same_start]).OnlyEnforceIf(same_slot)
                model.AddBoolOr([c_var.Not(), same_start.Not()]).OnlyEnforceIf(same_slot.Not())
                diff_lits.append(same_slot.Not())
            if diff_lits:
                model.AddBoolOr(diff_lits)

    model.Maximize(sum(objective_terms))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = 5.0
    status = solver.Solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError(f"CP-SAT solver could not find a feasible schedule (status={status}).")

    assignments: list[ScheduledJob] = []
    deferred_jobs: list[tuple[int, str]] = []

    for job in working_state.jobs:
        opt = options_by_job[job.id]
        if opt.is_locked and opt.locked_assignment is not None:
            assignments.append(opt.locked_assignment)
            continue

        if solver.Value(run_today_vars[job.id]) == 1:
            s_min = solver.Value(start_vars[job.id])
            e_min = solver.Value(end_vars[job.id])
            chosen_bay, chosen_tech = _extract_chosen_pair(
                solver, choice_vars, job.id, opt
            )
            assignments.append(
                ScheduledJob(
                    job_id=job.id,
                    bay_id=chosen_bay,
                    technician_id=chosen_tech,
                    start_time=minutes_to_time(s_min),
                    end_time=minutes_to_time(e_min),
                    day_offset=0,
                    status="scheduled",
                )
            )
        else:
            deferred_jobs.append((-job.priority, job.id))

    # Schedule any deferred jobs onto tomorrow starting at tomorrow_start (09:30).
    deferred_jobs.sort()
    tomorrow_assignments = _schedule_deferred_tomorrow(
        state=state,
        deferred_job_ids=[jid for _, jid in deferred_jobs],
        tomorrow_start_min=parse_time_to_minutes(tomorrow_start),
    )
    assignments.extend(tomorrow_assignments)

    assignments.sort(
        key=lambda a: (a.day_offset, parse_time_to_minutes(a.start_time), a.bay_id, a.job_id)
    )
    return Plan(
        plan_id=f"plan-{uuid4().hex[:8]}",
        shift_start=working_state.shift_start,
        shift_end=working_state.shift_end,
        assignments=assignments,
        approved=False,
    )


def _extract_chosen_pair(
    solver: cp_model.CpSolver,
    choice_vars: dict[tuple[str, str, str], cp_model.IntVar],
    job_id: str,
    opt: JobOptions,
) -> tuple[str, str]:
    for bay_id in opt.feasible_bay_ids:
        for tech_id in opt.feasible_technician_ids:
            var = choice_vars.get((job_id, bay_id, tech_id))
            if var is not None and solver.Value(var) == 1:
                return bay_id, tech_id
    raise RuntimeError(f"Solver assigned job {job_id} today without selecting bay/tech.")


def _schedule_deferred_tomorrow(
    state: ShopState,
    deferred_job_ids: list[str],
    tomorrow_start_min: int,
) -> list[ScheduledJob]:
    """Place deferred jobs on tomorrow's calendar starting at *tomorrow_start_min*."""
    jobs_by_id = {j.id: j for j in state.jobs}
    bay_free: dict[str, int] = {b.id: tomorrow_start_min for b in state.bays}
    tech_free: dict[str, int] = {t.id: tomorrow_start_min for t in state.technicians}
    orig_slots = {a.job_id: a for a in state.active_plan.assignments}

    result: list[ScheduledJob] = []
    for job_id in deferred_job_ids:
        job = jobs_by_id[job_id]
        orig = orig_slots.get(job_id)

        # Prefer original technician/bay tomorrow when skilled/compatible.
        candidate_techs = [
            t.id for t in state.technicians if t.has_skill(job.required_skill)
        ]
        if orig and orig.technician_id in candidate_techs:
            candidate_techs.remove(orig.technician_id)
            candidate_techs.insert(0, orig.technician_id)

        candidate_bays = [
            b.id
            for b in state.bays
            if job.bay_type == "any" or b.bay_type == job.bay_type
        ]
        if orig and orig.bay_id in candidate_bays:
            candidate_bays.remove(orig.bay_id)
            candidate_bays.insert(0, orig.bay_id)

        best_start = None
        best_pair = (candidate_bays[0], candidate_techs[0])
        for bay_id in candidate_bays:
            for tech_id in candidate_techs:
                start_m = max(bay_free[bay_id], tech_free[tech_id])
                if best_start is None or start_m < best_start:
                    best_start = start_m
                    best_pair = (bay_id, tech_id)

        assert best_start is not None
        end_m = best_start + job.duration_minutes
        bay_id, tech_id = best_pair
        bay_free[bay_id] = end_m
        tech_free[tech_id] = end_m

        result.append(
            ScheduledJob(
                job_id=job_id,
                bay_id=bay_id,
                technician_id=tech_id,
                start_time=minutes_to_time(best_start),
                end_time=minutes_to_time(end_m),
                day_offset=1,
                status="deferred",
            )
        )
    return result


def validate_plan(
    state: ShopState,
    plan: Plan,
    events: list[Event] | None = None,
) -> list[str]:
    """Verify that *plan* satisfies all hard workshop rules; returns violation messages."""
    working = apply_events_if_needed(state, events)
    violations: list[str] = []

    bays_by_id = {b.id: b for b in working.bays}
    techs_by_id = {t.id: t for t in working.technicians}
    parts_by_id = {p.id: p for p in working.parts}
    jobs_by_id = {j.id: j for j in working.jobs}

    shift_start_min = parse_time_to_minutes(plan.shift_start)
    shift_end_min = parse_time_to_minutes(plan.shift_end)

    today_slots = [a for a in plan.assignments if a.day_offset == 0]
    for slot in today_slots:
        job = jobs_by_id.get(slot.job_id)
        bay = bays_by_id.get(slot.bay_id)
        tech = techs_by_id.get(slot.technician_id)
        if job is None or bay is None or tech is None:
            violations.append(f"Unknown job/bay/tech in assignment {slot.job_id}")
            continue

        s_min = parse_time_to_minutes(slot.start_time)
        e_min = parse_time_to_minutes(slot.end_time)
        if e_min - s_min != job.duration_minutes:
            violations.append(f"{job.id}: duration mismatch")
        if s_min < shift_start_min or e_min > shift_end_min:
            violations.append(f"{job.id}: outside shift bounds ({slot.start_time}-{slot.end_time})")
        if not tech.available:
            violations.append(f"{job.id}: assigned unavailable technician {tech.id}")
        if not tech.has_skill(job.required_skill):
            violations.append(f"{job.id}: tech {tech.id} lacks skill {job.required_skill}")
        if job.bay_type != "any" and bay.bay_type != job.bay_type:
            violations.append(f"{job.id}: bay {bay.id} ({bay.bay_type}) != {job.bay_type}")
        if job.required_part_id and job.required_part_id in parts_by_id:
            part = parts_by_id[job.required_part_id]
            if not part.available_today or s_min < parse_time_to_minutes(part.eta):
                violations.append(f"{job.id}: starts before part {part.id} ETA ({part.eta})")

    # Check pairwise overlaps on same bay or same technician on the same day.
    for day in {a.day_offset for a in plan.assignments}:
        day_slots = [a for a in plan.assignments if a.day_offset == day]
        for i, a in enumerate(day_slots):
            a_s, a_e = parse_time_to_minutes(a.start_time), parse_time_to_minutes(a.end_time)
            for b in day_slots[i + 1 :]:
                b_s, b_e = parse_time_to_minutes(b.start_time), parse_time_to_minutes(b.end_time)
                overlaps = a_s < b_e and b_s < a_e
                if overlaps and a.bay_id == b.bay_id:
                    violations.append(f"Bay overlap on {a.bay_id}: {a.job_id} and {b.job_id}")
                if overlaps and a.technician_id == b.technician_id:
                    violations.append(
                        f"Tech overlap on {a.technician_id}: {a.job_id} and {b.job_id}"
                    )

    return violations


def apply_events_if_needed(state: ShopState, events: list[Event] | None) -> ShopState:
    if not events:
        return state
    from baysync.store import apply_events_to_state

    return apply_events_to_state(state, events)
