"""End-to-end multi-agent orchestration with risk-tiered autonomy and human approval."""

from __future__ import annotations

from pydantic import BaseModel

from baysync.benchmark import manual_fcfs_replan
from baysync.comms import CommsDraft, ScheduleDiff, compute_schedule_diffs, draft_communications
from baysync.intake import parse_disruption
from baysync.models import (
    Event,
    Plan,
    PlanAlternative,
    PlanMetrics,
    RippleImpact,
    RiskAssessment,
    ShopState,
    parse_time_to_minutes,
)
from baysync.optimiser import (
    compute_plan_metrics,
    solve_schedule_alternatives,
    validate_plan,
)
from baysync.options import JobOptions, compute_job_options
from baysync.ripple import analyze_ripple
from baysync.store import StateStore


def assess_proposal_risk(
    state: ShopState,
    events: list[Event],
    proposed_plan: Plan,
    diffs: list[ScheduleDiff],
) -> RiskAssessment:
    """Classify a proposed schedule as 'low' or 'high' operational risk."""
    reasons: list[str] = []
    old_by_id = {a.job_id: a for a in state.active_plan.assignments}
    jobs_by_id = {j.id: j for j in state.jobs}

    for ev in events:
        if ev.event_type in ("walk_in", "no_show"):
            reasons.append(f"Scope change event ({ev.event_type})")

    if any(d.change_kind == "deferred" for d in diffs):
        reasons.append("One or more jobs deferred to tomorrow")

    for slot in proposed_plan.assignments:
        old = old_by_id.get(slot.job_id)
        if old is not None:
            if old.technician_id != slot.technician_id:
                reasons.append(f"Technician reassigned on {slot.job_id} ({old.technician_id} -> {slot.technician_id})")
            shift_delta = abs(
                parse_time_to_minutes(slot.start_time) - parse_time_to_minutes(old.start_time)
            )
            if shift_delta > 30:
                reasons.append(f"{slot.job_id} shifted by {shift_delta}m (>30m)")

        job = jobs_by_id.get(slot.job_id)
        if job is not None and slot.day_offset == 0:
            if parse_time_to_minutes(slot.end_time) > parse_time_to_minutes(job.promised_deadline):
                reasons.append(f"{slot.job_id} finishes past promised deadline {job.promised_deadline}")

    if reasons:
        return RiskAssessment(risk_level="high", reasons=reasons, auto_applied=False)
    return RiskAssessment(
        risk_level="low",
        reasons=["Small in-shift adjustment (<=30m) with no deferrals, tech swaps, or deadline misses."],
        auto_applied=False,
    )


class ProposalBundle(BaseModel):
    """Complete decision package presented to the Service Manager for approval."""

    events: list[Event]
    intake_source: str
    impacts: list[RippleImpact]
    options: dict[str, JobOptions]
    proposed_plan: Plan
    alternatives: list[PlanAlternative] = []
    diffs: list[ScheduleDiff]
    comms: CommsDraft
    risk: RiskAssessment
    baseline_metrics: PlanMetrics | None = None
    baysync_metrics: PlanMetrics | None = None
    violations: list[str]


class BaySyncOrchestrator:
    """Coordinates intake -> ripple -> options -> CP-SAT -> comms -> approval gate."""

    def __init__(self, store: StateStore | None = None) -> None:
        self.store = store or StateStore()

    def propose_from_text(
        self,
        text: str,
        default_time: str = "09:15",
        use_llm: bool = True,
        auto_apply_low_risk: bool = False,
    ) -> ProposalBundle:
        """Parse free-text disruption notes, re-plan, and stage a proposal."""
        state = self.store.load()
        intake_result = parse_disruption(
            text=text,
            state=state,
            default_time=default_time,
            use_llm=use_llm,
        )
        return self.propose_from_events(
            events=intake_result.events,
            intake_source=intake_result.source,
            use_llm=use_llm,
            auto_apply_low_risk=auto_apply_low_risk,
        )

    def propose_from_events(
        self,
        events: list[Event],
        intake_source: str = "structured",
        use_llm: bool = True,
        auto_apply_low_risk: bool = False,
    ) -> ProposalBundle:
        """Analyze ripple, solve alternatives with CP-SAT, draft comms, and stage/apply."""
        state = self.store.load()
        reported_at = events[-1].reported_at if events else state.shift_start

        _, impacts = analyze_ripple(state, events)
        _, options = compute_job_options(state, events, reported_at=reported_at)

        alternatives = solve_schedule_alternatives(state, events, reported_at=reported_at)
        if not alternatives:
            raise RuntimeError("Solver could not generate any valid schedule.")

        proposed_plan = alternatives[0].plan
        diffs = compute_schedule_diffs(state, proposed_plan)
        risk = assess_proposal_risk(state, events, proposed_plan, diffs)

        # If auto-apply is enabled and a same-completion alternative is low-risk (e.g. Minimal Disruption),
        # prefer it over aggressively pulling unrelated jobs forward.
        if auto_apply_low_risk and risk.risk_level != "low":
            best_metrics = alternatives[0].metrics
            for alt in alternatives[1:]:
                if (
                    alt.metrics.today_completed >= best_metrics.today_completed
                    and alt.metrics.tardy_minutes <= best_metrics.tardy_minutes
                    and alt.metrics.overtime_minutes <= best_metrics.overtime_minutes
                ):
                    alt_diffs = compute_schedule_diffs(state, alt.plan)
                    alt_risk = assess_proposal_risk(state, events, alt.plan, alt_diffs)
                    if alt_risk.risk_level == "low":
                        proposed_plan = alt.plan
                        diffs = alt_diffs
                        risk = alt_risk
                        alternatives = [alt] + [a for a in alternatives if a.plan.plan_id != alt.plan.plan_id]
                        break

        violations = validate_plan(state, proposed_plan, events)
        if violations:
            raise RuntimeError(f"Solver produced invalid plan: {violations}")
        comms = draft_communications(
            state=state,
            events=events,
            impacts=impacts,
            proposed_plan=proposed_plan,
            use_llm=use_llm,
        )

        baseline_plan = manual_fcfs_replan(state, events, reported_at=reported_at)
        baseline_metrics = compute_plan_metrics(state, baseline_plan)
        baysync_metrics = alternatives[0].metrics

        # Stage only — active_plan and live resources stay untouched until approve().
        self.store.stage_proposal(
            proposed_plan=proposed_plan,
            events=events,
            summary=comms.manager_summary,
            alternatives=alternatives,
        )

        if auto_apply_low_risk and risk.risk_level == "low":
            self.store.approve_proposal(approved_by="BaySync Auto-Apply (Low-Risk)")
            risk.auto_applied = True

        return ProposalBundle(
            events=events,
            intake_source=intake_source,
            impacts=impacts,
            options=options,
            proposed_plan=proposed_plan,
            alternatives=alternatives,
            diffs=diffs,
            comms=comms,
            risk=risk,
            baseline_metrics=baseline_metrics,
            baysync_metrics=baysync_metrics,
            violations=violations,
        )

    def select_alternative(self, plan_id: str) -> ShopState:
        """Switch the staged proposal to another CP-SAT alternative before approval."""
        return self.store.select_proposed_plan(plan_id)

    def apply_manual_override(self, updated_plan: Plan, events: list[Event]) -> list[str]:
        """Validate a manager's manual slot override and persist it if valid."""
        state = self.store.load()
        violations = validate_plan(state, updated_plan, events)
        if violations:
            return violations
        self.store.update_proposed_plan(updated_plan)
        return []

    def approve(self, approved_by: str = "Service Manager") -> ShopState:
        """Approve and commit the currently staged proposal."""
        return self.store.approve_proposal(approved_by=approved_by)

    def reject(
        self,
        rejected_by: str = "Service Manager",
        reason: str = "Rejected by manager",
    ) -> ShopState:
        """Reject the currently staged proposal without changing the active plan."""
        return self.store.reject_proposal(rejected_by=rejected_by, reason=reason)
