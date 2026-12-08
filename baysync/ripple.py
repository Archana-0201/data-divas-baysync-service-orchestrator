"""NetworkX dependency graph and ripple-impact analyzer for BaySync."""

from __future__ import annotations

from collections import deque

import networkx as nx

from baysync.models import (
    Event,
    Job,
    RippleImpact,
    ScheduledJob,
    ShopState,
    parse_time_to_minutes,
)


def build_dependency_graph(state: ShopState) -> nx.DiGraph:
    """Build a directed job-dependency graph from the active plan and parts.

    Edges represent:
      - ``bay_sequence``: consecutive jobs sharing the same physical bay.
      - ``tech_sequence``: consecutive jobs sharing the same technician.
      - ``part_dependency``: spare part node -> job requiring that part.
    """
    graph = nx.DiGraph()
    jobs_by_id = {j.id: j for j in state.jobs}

    # Add job nodes for all today's scheduled assignments.
    today_assignments = [a for a in state.active_plan.assignments if a.day_offset == 0]
    for slot in today_assignments:
        job = jobs_by_id.get(slot.job_id)
        if job is None:
            continue
        graph.add_node(
            slot.job_id,
            kind="job",
            job=job,
            assignment=slot,
        )

    # Add part dependency nodes and edges.
    for part in state.parts:
        part_node = f"part:{part.id}"
        graph.add_node(part_node, kind="part", part=part)

    for slot in today_assignments:
        job = jobs_by_id.get(slot.job_id)
        if job and job.required_part_id:
            part_node = f"part:{job.required_part_id}"
            if part_node not in graph:
                graph.add_node(part_node, kind="part")
            _add_relation_edge(graph, part_node, job.id, "part_dependency")

    # Add shared bay sequence edges.
    _add_sequence_edges(graph, today_assignments, key_attr="bay_id", relation="bay_sequence")
    # Add shared technician sequence edges.
    _add_sequence_edges(
        graph, today_assignments, key_attr="technician_id", relation="tech_sequence"
    )

    return graph


def _add_relation_edge(graph: nx.DiGraph, source: str, target: str, relation: str) -> None:
    if graph.has_edge(source, target):
        relations: list[str] = graph[source][target].setdefault("relations", [])
        if relation not in relations:
            relations.append(relation)
    else:
        graph.add_edge(source, target, relations=[relation])


def _add_sequence_edges(
    graph: nx.DiGraph,
    assignments: list[ScheduledJob],
    key_attr: str,
    relation: str,
) -> None:
    grouped: dict[str, list[ScheduledJob]] = {}
    for slot in assignments:
        grouped.setdefault(getattr(slot, key_attr), []).append(slot)

    for group in grouped.values():
        ordered = sorted(group, key=lambda s: parse_time_to_minutes(s.start_time))
        for prev_slot, next_slot in zip(ordered, ordered[1:]):
            _add_relation_edge(graph, prev_slot.job_id, next_slot.job_id, relation)


def analyze_ripple(
    state: ShopState,
    events: list[Event],
) -> tuple[nx.DiGraph, list[RippleImpact]]:
    """Walk the dependency graph from *events* and rank impacted jobs (0-100 severity)."""
    graph = build_dependency_graph(state)
    jobs_by_id = {j.id: j for j in state.jobs}
    slots_by_job = {a.job_id: a for a in state.active_plan.assignments if a.day_offset == 0}

    direct_reasons: dict[str, list[str]] = {}
    estimated_delay: dict[str, int] = {}

    for ev in events:
        event_min = parse_time_to_minutes(ev.reported_at)

        if ev.event_type == "tech_absent" and ev.technician_id:
            for slot in slots_by_job.values():
                if (
                    slot.technician_id.lower() == ev.technician_id.lower()
                    and parse_time_to_minutes(slot.end_time) > event_min
                ):
                    direct_reasons.setdefault(slot.job_id, []).append(
                        f"Assigned technician {slot.technician_id} is absent"
                    )
                    job = jobs_by_id[slot.job_id]
                    # Absent technician removes the resource for at least the job's duration.
                    estimated_delay[slot.job_id] = max(
                        estimated_delay.get(slot.job_id, 0), job.duration_minutes
                    )

        elif ev.event_type == "part_delay" and ev.part_id:
            part_node = f"part:{ev.part_id}"
            new_eta_min = parse_time_to_minutes(ev.new_eta) if ev.new_eta else event_min
            if part_node in graph:
                for neighbor in graph.successors(part_node):
                    slot = slots_by_job.get(neighbor)
                    if slot is None:
                        continue
                    planned_start = parse_time_to_minutes(slot.start_time)
                    delay = max(0, new_eta_min - planned_start)
                    if delay > 0:
                        direct_reasons.setdefault(neighbor, []).append(
                            f"Part '{ev.part_id}' delayed to {ev.new_eta}"
                        )
                        estimated_delay[neighbor] = max(
                            estimated_delay.get(neighbor, 0), delay
                        )

        elif ev.event_type == "no_show" and ev.job_id:
            if ev.job_id in slots_by_job:
                direct_reasons.setdefault(ev.job_id, []).append("Customer no-show")
                estimated_delay[ev.job_id] = max(estimated_delay.get(ev.job_id, 0), 60)

        elif ev.event_type == "walk_in" and ev.walk_in_job is not None:
            # Walk-in competes with remaining unstarted jobs matching skill or bay type.
            for slot in slots_by_job.values():
                if parse_time_to_minutes(slot.start_time) >= event_min:
                    job = jobs_by_id[slot.job_id]
                    if (
                        job.required_skill.lower() == ev.walk_in_job.required_skill.lower()
                        or job.bay_type == ev.walk_in_job.bay_type
                    ):
                        direct_reasons.setdefault(slot.job_id, []).append(
                            f"Contends with walk-in {ev.walk_in_job.id}"
                        )
                        estimated_delay[slot.job_id] = max(
                            estimated_delay.get(slot.job_id, 0),
                            ev.walk_in_job.duration_minutes,
                        )

    # Walk downstream via BFS from every direct job to find cascade impacts.
    cascade_reasons: dict[str, list[str]] = {}
    queue: deque[tuple[str, int]] = deque((jid, estimated_delay[jid]) for jid in direct_reasons)

    while queue:
        current_id, upstream_delay = queue.popleft()
        current_slot = slots_by_job.get(current_id)
        if current_slot is None:
            continue
        current_end = parse_time_to_minutes(current_slot.end_time)

        for next_id in graph.successors(current_id):
            next_slot = slots_by_job.get(next_id)
            if next_slot is None:
                continue
            gap = max(0, parse_time_to_minutes(next_slot.start_time) - current_end)
            propagated_delay = max(0, upstream_delay - gap)
            if propagated_delay <= 0:
                propagated_delay = upstream_delay

            if next_id not in direct_reasons:
                relations = ", ".join(graph[current_id][next_id].get("relations", []))
                reason = f"Follows {current_id} ({relations})"
                reasons = cascade_reasons.setdefault(next_id, [])
                if reason not in reasons:
                    reasons.append(reason)

            if propagated_delay > estimated_delay.get(next_id, 0):
                estimated_delay[next_id] = propagated_delay
                queue.append((next_id, propagated_delay))

    impacts: list[RippleImpact] = []
    for job_id, reasons in direct_reasons.items():
        job = jobs_by_id[job_id]
        slot = slots_by_job[job_id]
        delay = estimated_delay.get(job_id, 0)
        severity, lost_slack = _score_severity(job, slot, delay, is_direct=True)
        impacts.append(
            RippleImpact(
                job_id=job_id,
                impact_type="direct",
                severity=severity,
                reason="; ".join(reasons),
                slack_lost_minutes=lost_slack,
            )
        )

    for job_id, reasons in cascade_reasons.items():
        if job_id in direct_reasons:
            continue
        job = jobs_by_id[job_id]
        slot = slots_by_job[job_id]
        delay = estimated_delay.get(job_id, 0)
        severity, lost_slack = _score_severity(job, slot, delay, is_direct=False)
        impacts.append(
            RippleImpact(
                job_id=job_id,
                impact_type="cascade",
                severity=severity,
                reason="; ".join(reasons),
                slack_lost_minutes=lost_slack,
            )
        )

    impacts.sort(key=lambda r: (-r.severity, r.job_id))
    return graph, impacts


def _score_severity(
    job: Job,
    slot: ScheduledJob,
    delay_minutes: int,
    is_direct: bool,
) -> tuple[int, int]:
    """Compute a 0-100 severity score from priority, lost slack, and deadline proximity."""
    deadline_min = parse_time_to_minutes(job.promised_deadline)
    planned_end_min = parse_time_to_minutes(slot.end_time)
    planned_start_min = parse_time_to_minutes(slot.start_time)

    baseline_slack = max(0, deadline_min - planned_end_min)
    projected_end = planned_end_min + delay_minutes
    remaining_slack = max(0, deadline_min - projected_end)
    slack_lost = max(0, min(delay_minutes, max(delay_minutes, baseline_slack - remaining_slack)))

    # 1. Priority component (max 45 pts): P3=45, P2=30, P1=15
    priority_score = job.priority * 15

    # 2. Lost slack component (max 30 pts)
    slack_score = min(30, round(slack_lost / 4))

    # 3. Deadline proximity / schedule tightness after disruption (max 20 pts)
    window = max(1, deadline_min - (planned_start_min + delay_minutes))
    tightness = min(1.0, job.duration_minutes / window)
    proximity_score = round(tightness * 20)

    # 4. Direct disruption weight (5 pts)
    direct_bonus = 5 if is_direct else 0

    total = max(0, min(100, priority_score + slack_score + proximity_score + direct_bonus))
    return total, slack_lost
