"""Manual FCFS baseline simulator and KPI benchmark suite for BaySync."""

from __future__ import annotations

from time import perf_counter
from uuid import uuid4

from pydantic import BaseModel

from baysync.models import (
    Event,
    Job,
    Plan,
    PlanMetrics,
    ScheduledJob,
    ShopState,
    minutes_to_time,
    parse_time_to_minutes,
)
from baysync.optimiser import compute_plan_metrics, solve_schedule
from baysync.options import compute_job_options


class ScenarioBenchmark(BaseModel):
    """Per-scenario comparison between Manual FCFS baseline and BaySync CP-SAT."""

    name: str
    disruption_types: list[str]
    baseline_metrics: PlanMetrics
    baysync_metrics: PlanMetrics
    completion_delta_pct: float
    idle_bay_delta_min: int
    overtime_delta_min: int
    tardy_delta_min: int


class BenchmarkReport(BaseModel):
    """Aggregate KPI report across all simulated disruption scenarios."""

    scenarios: list[ScenarioBenchmark]
    avg_cpsat_solve_ms: float
    avg_baseline_completion_pct: float
    avg_baysync_completion_pct: float
    completion_gain_pct: float
    total_baseline_idle_min: int
    total_baysync_idle_min: int
    idle_bay_reduction_pct: float
    total_baseline_overtime_min: int
    total_baysync_overtime_min: int
    overtime_reduction_pct: float


def manual_fcfs_replan(
    state: ShopState,
    events: list[Event],
    reported_at: str | None = None,
    tomorrow_start: str = "09:30",
    max_overtime_minutes: int = 90,
) -> Plan:
    """Simulate greedy First-Come-First-Served manual re-planning without lookahead.

    In-progress jobs stay locked; remaining jobs are placed in original schedule order
    (walk-ins last), preferring their original bay/technician even if that leaves idle
    gaps or pushes completion into overtime (up to *max_overtime_minutes*).
    """
    working_state, options_by_job = compute_job_options(state, events, reported_at)
    if reported_at is None:
        reported_at = events[-1].reported_at if events else working_state.shift_start

    reported_min = parse_time_to_minutes(reported_at)
    shift_start_min = parse_time_to_minutes(working_state.shift_start)
    shift_end_min = parse_time_to_minutes(working_state.shift_end)
    hard_cap_min = shift_end_min + max_overtime_minutes

    orig_order = {a.job_id: idx for idx, a in enumerate(state.active_plan.assignments)}
    orig_slots = {a.job_id: a for a in state.active_plan.assignments}

    bay_intervals: dict[str, list[tuple[int, int]]] = {b.id: [] for b in working_state.bays}
    tech_intervals: dict[str, list[tuple[int, int]]] = {
        t.id: [] for t in working_state.technicians if t.available
    }

    assignments: list[ScheduledJob] = []
    remaining_jobs: list[Job] = []

    for job in working_state.jobs:
        opt = options_by_job[job.id]
        if opt.is_locked and opt.locked_assignment is not None:
            slot = opt.locked_assignment
            s_min = parse_time_to_minutes(slot.start_time)
            e_min = parse_time_to_minutes(slot.end_time)
            bay_intervals[slot.bay_id].append((s_min, e_min))
            tech_intervals[slot.technician_id].append((s_min, e_min))
            assignments.append(slot)
        else:
            remaining_jobs.append(job)

    remaining_jobs.sort(key=lambda j: (orig_order.get(j.id, 9999), j.id))

    deferred_jobs: list[Job] = []
    for job in remaining_jobs:
        opt = options_by_job[job.id]
        if not opt.feasible_technician_ids or not opt.feasible_bay_ids:
            deferred_jobs.append(job)
            continue

        part_ready = parse_time_to_minutes(opt.earliest_part_time)
        earliest = max(shift_start_min, reported_min, part_ready)
        if earliest + job.duration_minutes > hard_cap_min:
            deferred_jobs.append(job)
            continue

        orig = orig_slots.get(job.id)
        # Manual planner tries original bay/tech first before checking alternatives.
        tech_candidates = list(opt.feasible_technician_ids)
        if orig and orig.technician_id in tech_candidates:
            tech_candidates.remove(orig.technician_id)
            tech_candidates.insert(0, orig.technician_id)

        bay_candidates = list(opt.feasible_bay_ids)
        if orig and orig.bay_id in bay_candidates:
            bay_candidates.remove(orig.bay_id)
            bay_candidates.insert(0, orig.bay_id)

        placed = False
        for bay_id in bay_candidates:
            for tech_id in tech_candidates:
                start_m = _earliest_gap(
                    earliest,
                    job.duration_minutes,
                    hard_cap_min,
                    bay_intervals[bay_id],
                    tech_intervals[tech_id],
                )
                # Manual advisor only pushes past 16:00 if it keeps the original bay/tech, or if started before 16:00.
                if start_m is not None and start_m < shift_end_min:
                    end_m = start_m + job.duration_minutes
                    bay_intervals[bay_id].append((start_m, end_m))
                    tech_intervals[tech_id].append((start_m, end_m))
                    assignments.append(
                        ScheduledJob(
                            job_id=job.id,
                            bay_id=bay_id,
                            technician_id=tech_id,
                            start_time=minutes_to_time(start_m),
                            end_time=minutes_to_time(end_m),
                            day_offset=0,
                            status="scheduled",
                        )
                    )
                    placed = True
                    break
            if placed:
                break

        if not placed:
            deferred_jobs.append(job)

    # Schedule deferred jobs tomorrow starting at tomorrow_start.
    tom_start_min = parse_time_to_minutes(tomorrow_start)
    tom_bay_free = {b.id: tom_start_min for b in state.bays}
    tom_tech_free = {t.id: tom_start_min for t in state.technicians}
    for job in deferred_jobs:
        tech_id = next(
            (t.id for t in state.technicians if t.has_skill(job.required_skill)),
            state.technicians[0].id,
        )
        bay_id = next(
            (b.id for b in state.bays if job.bay_type == "any" or b.bay_type == job.bay_type),
            state.bays[0].id,
        )
        start_m = max(tom_bay_free[bay_id], tom_tech_free[tech_id])
        end_m = start_m + job.duration_minutes
        tom_bay_free[bay_id] = end_m
        tom_tech_free[tech_id] = end_m
        assignments.append(
            ScheduledJob(
                job_id=job.id,
                bay_id=bay_id,
                technician_id=tech_id,
                start_time=minutes_to_time(start_m),
                end_time=minutes_to_time(end_m),
                day_offset=1,
                status="deferred",
            )
        )

    actual_end = max(
        [shift_end_min] + [parse_time_to_minutes(a.end_time) for a in assignments if a.day_offset == 0]
    )
    return Plan(
        plan_id=f"fcfs-{uuid4().hex[:8]}",
        shift_start=working_state.shift_start,
        shift_end=minutes_to_time(actual_end),
        assignments=assignments,
        approved=False,
    )


def _earliest_gap(
    earliest: int,
    duration: int,
    limit: int,
    bay_busy: list[tuple[int, int]],
    tech_busy: list[tuple[int, int]],
) -> int | None:
    """Find the earliest start >= *earliest* finishing by *limit* with no overlaps."""
    combined = sorted(bay_busy + tech_busy)
    candidate = earliest
    for b_start, b_end in combined:
        if candidate + duration <= b_start:
            break
        if candidate < b_end and b_start < candidate + duration:
            candidate = max(candidate, b_end)
    return candidate if candidate + duration <= limit else None


def default_benchmark_scenarios() -> list[tuple[str, list[Event]]]:
    """Return a multi-disruption suite covering all four BaySync event types."""
    return [
        (
            "1. Compound 09:15 (Suresh absent + clutch kit 13:00)",
            [
                Event(event_type="tech_absent", reported_at="09:15", technician_id="Suresh"),
                Event(
                    event_type="part_delay",
                    reported_at="09:15",
                    part_id="clutch_kit",
                    new_eta="13:00",
                ),
            ],
        ),
        (
            "2. Part Delay + Walk-in Brakes (clutch kit 12:30 + 10:30 walk-in)",
            [
                Event(
                    event_type="part_delay",
                    reported_at="10:30",
                    part_id="clutch_kit",
                    new_eta="12:30",
                ),
                Event(
                    event_type="walk_in",
                    reported_at="10:30",
                    walk_in_job=Job(
                        id="W1",
                        name="Walk-in Brake Fault",
                        bay_type="lift",
                        required_skill="brakes",
                        duration_minutes=90,
                        priority=1,
                        promised_deadline="15:30",
                        customer_name="Walk-in Customer",
                    ),
                ),
            ],
        ),
        (
            "3. Tech Absence + AC Walk-in (Suresh absent + 10:30 walk-in)",
            [
                Event(event_type="tech_absent", reported_at="10:30", technician_id="Suresh"),
                Event(
                    event_type="walk_in",
                    reported_at="10:30",
                    walk_in_job=Job(
                        id="W2",
                        name="Walk-in AC Repair",
                        bay_type="lift",
                        required_skill="ac",
                        duration_minutes=90,
                        priority=1,
                        promised_deadline="16:00",
                        customer_name="Walk-in Customer 2",
                    ),
                ),
            ],
        ),
        (
            "4. No-Show + Walk-in Oil (J5 no-show + W3 oil walk-in)",
            [
                Event(event_type="no_show", reported_at="10:30", job_id="J5"),
                Event(
                    event_type="walk_in",
                    reported_at="10:30",
                    walk_in_job=Job(
                        id="W3",
                        name="Walk-in Express Oil",
                        bay_type="lift",
                        required_skill="oil",
                        duration_minutes=60,
                        priority=2,
                        promised_deadline="14:00",
                        customer_name="Walk-in Customer 3",
                    ),
                ),
            ],
        ),
    ]


def run_benchmark_suite(state: ShopState) -> BenchmarkReport:
    """Compare Manual FCFS baseline vs. BaySync CP-SAT across all disruption scenarios."""
    scenario_results: list[ScenarioBenchmark] = []
    solve_times: list[float] = []

    for name, events in default_benchmark_scenarios():
        reported_at = events[-1].reported_at
        fcfs_plan = manual_fcfs_replan(state, events, reported_at=reported_at)
        fcfs_metrics = compute_plan_metrics(state, fcfs_plan)

        t0 = perf_counter()
        cp_plan = solve_schedule(state, events, reported_at=reported_at)
        solve_ms = (perf_counter() - t0) * 1000.0
        cp_metrics = compute_plan_metrics(state, cp_plan, solve_time_ms=solve_ms)
        solve_times.append(solve_ms)

        scenario_results.append(
            ScenarioBenchmark(
                name=name,
                disruption_types=sorted({e.event_type for e in events}),
                baseline_metrics=fcfs_metrics,
                baysync_metrics=cp_metrics,
                completion_delta_pct=round(cp_metrics.completion_pct - fcfs_metrics.completion_pct, 1),
                idle_bay_delta_min=cp_metrics.idle_bay_minutes - fcfs_metrics.idle_bay_minutes,
                overtime_delta_min=cp_metrics.overtime_minutes - fcfs_metrics.overtime_minutes,
                tardy_delta_min=cp_metrics.tardy_minutes - fcfs_metrics.tardy_minutes,
            )
        )

    n = len(scenario_results) or 1
    avg_base_comp = round(sum(s.baseline_metrics.completion_pct for s in scenario_results) / n, 1)
    avg_cp_comp = round(sum(s.baysync_metrics.completion_pct for s in scenario_results) / n, 1)
    tot_base_idle = sum(s.baseline_metrics.idle_bay_minutes for s in scenario_results)
    tot_cp_idle = sum(s.baysync_metrics.idle_bay_minutes for s in scenario_results)
    tot_base_ot = sum(s.baseline_metrics.overtime_minutes for s in scenario_results)
    tot_cp_ot = sum(s.baysync_metrics.overtime_minutes for s in scenario_results)

    idle_red = (
        round(((tot_base_idle - tot_cp_idle) / tot_base_idle) * 100.0, 1)
        if tot_base_idle > 0
        else 0.0
    )
    ot_red = (
        round(((tot_base_ot - tot_cp_ot) / tot_base_ot) * 100.0, 1)
        if tot_base_ot > 0
        else 0.0
    )

    return BenchmarkReport(
        scenarios=scenario_results,
        avg_cpsat_solve_ms=round(sum(solve_times) / n, 2),
        avg_baseline_completion_pct=avg_base_comp,
        avg_baysync_completion_pct=avg_cp_comp,
        completion_gain_pct=round(avg_cp_comp - avg_base_comp, 1),
        total_baseline_idle_min=tot_base_idle,
        total_baysync_idle_min=tot_cp_idle,
        idle_bay_reduction_pct=idle_red,
        total_baseline_overtime_min=tot_base_ot,
        total_baysync_overtime_min=tot_cp_ot,
        overtime_reduction_pct=ot_red,
    )
