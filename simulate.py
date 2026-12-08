"""CLI scenario runner and KPI benchmark for BaySync."""

from __future__ import annotations

import argparse
from pathlib import Path

from baysync.benchmark import run_benchmark_suite
from baysync.orchestrator import BaySyncOrchestrator
from baysync.store import DEFAULT_STATE_PATH, StateStore

DEFAULT_SCENARIO = "At 09:15 Suresh is absent all day and clutch kit ETA moved to 13:00"


def run_simulation(
    text: str = DEFAULT_SCENARIO,
    approve: bool = False,
    state_path: Path | str = DEFAULT_STATE_PATH,
    use_llm: bool = True,
    auto_apply_low_risk: bool = False,
) -> None:
    """Reset shop state, run the disruption pipeline, and print the proposal."""
    store = StateStore(state_path=state_path)
    store.reset_to_seed()
    orch = BaySyncOrchestrator(store=store)

    print("=== BaySync Disruption Simulation ===")
    print(f"Input: {text}\n")

    bundle = orch.propose_from_text(
        text,
        use_llm=use_llm,
        auto_apply_low_risk=auto_apply_low_risk,
    )

    print(f"[1] Parsed Events (source: {bundle.intake_source})")
    for ev in bundle.events:
        print(f"  - {ev.event_type} at {ev.reported_at}: {ev.model_dump(exclude_none=True)}")

    print("\n[2] Ripple Impacts (ranked by severity 0-100)")
    for imp in bundle.impacts:
        print(
            f"  - {imp.job_id}: {imp.impact_type.upper()} | severity={imp.severity} "
            f"| lost_slack={imp.slack_lost_minutes}m | {imp.reason}"
        )

    print(f"\n[3] Plan Options Generated ({len(bundle.alternatives)})")
    for idx, alt in enumerate(bundle.alternatives, start=1):
        m = alt.metrics
        print(
            f"  - Option {idx}: {alt.label} ({alt.plan.plan_id}) | "
            f"today={m.today_completed}/{m.total_jobs} ({m.completion_pct}%), "
            f"moves={m.moves_count}, idle={m.idle_bay_minutes}m, "
            f"overtime={m.overtime_minutes}m, solve={m.solve_time_ms:.1f}ms"
        )

    print("\n[4] Proposed Schedule Diff (Active plan unchanged until approved)")
    for diff in bundle.diffs:
        print(f"  - {diff.job_id} ({diff.job_name}) [{diff.change_kind}]: {diff.old_slot} -> {diff.new_slot}")
    print(f"  Hard rule violations: {len(bundle.violations)}")

    print(f"\n[5] Drafted Comms (source: {bundle.comms.source})")
    print(f"  Manager Summary: {bundle.comms.manager_summary}")
    for job_id, msg in bundle.comms.customer_messages.items():
        print(f"  SMS {job_id}: {msg}")
    for tech_id, notice in bundle.comms.technician_messages.items():
        print(f"  Tech {tech_id}: {notice}")

    state_before = store.load()
    print(
        f"\n[6] Autonomy & Approval Gate: risk={bundle.risk.risk_level.upper()} "
        f"(auto_applied={bundle.risk.auto_applied}) | "
        f"active_plan={state_before.active_plan.plan_id}, "
        f"proposed_plan={state_before.proposed_plan.plan_id if state_before.proposed_plan else None}"
    )

    if approve and state_before.proposed_plan is not None:
        committed = orch.approve(approved_by="CLI Manager")
        print(
            f"  APPROVED -> active_plan={committed.active_plan.plan_id}, "
            f"changelog_entries={len(committed.changelog)}"
        )


def run_benchmark(state_path: Path | str = DEFAULT_STATE_PATH) -> None:
    """Run the 4-disruption benchmark comparing BaySync CP-SAT vs. Manual FCFS."""
    store = StateStore(state_path=state_path)
    state = store.reset_to_seed()
    report = run_benchmark_suite(state)

    print("=== BaySync CP-SAT vs. Manual FCFS Baseline ===")
    for sc in report.scenarios:
        b = sc.baseline_metrics
        c = sc.baysync_metrics
        print(f"\n{sc.name}")
        print(
            f"  Manual FCFS : {b.today_completed}/{b.total_jobs} ({b.completion_pct}%), "
            f"idle={b.idle_bay_minutes}m, overtime={b.overtime_minutes}m, tardy={b.tardy_minutes}m"
        )
        print(
            f"  BaySync CP  : {c.today_completed}/{c.total_jobs} ({c.completion_pct}%), "
            f"idle={c.idle_bay_minutes}m, overtime={c.overtime_minutes}m, tardy={c.tardy_minutes}m, "
            f"solve={c.solve_time_ms:.1f}ms"
        )

    print("\n--- Aggregate KPI Summary ---")
    print(f"  Avg CP-SAT solve time   : {report.avg_cpsat_solve_ms:.1f} ms (target < 2 min)")
    print(
        f"  Same-day completion     : {report.avg_baysync_completion_pct}% vs {report.avg_baseline_completion_pct}% "
        f"({report.completion_gain_pct:+.1f} pp)"
    )
    print(
        f"  Idle bay time reduction : {report.idle_bay_reduction_pct:+.1f}% "
        f"({report.total_baysync_idle_min}m vs {report.total_baseline_idle_min}m)"
    )
    print(
        f"  Overtime reduction      : {report.overtime_reduction_pct:+.1f}% "
        f"({report.total_baysync_overtime_min}m vs {report.total_baseline_overtime_min}m)"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run a BaySync disruption simulation.")
    parser.add_argument("--text", default=DEFAULT_SCENARIO, help="Disruption report text")
    parser.add_argument("--approve", action="store_true", help="Commit proposal after review")
    parser.add_argument("--auto-apply", action="store_true", help="Auto-apply low-risk shifts")
    parser.add_argument("--offline", action="store_true", help="Force offline fallback")
    parser.add_argument("--benchmark", action="store_true", help="Run 4-scenario KPI benchmark vs FCFS")
    args = parser.parse_args()
    if args.benchmark:
        run_benchmark()
    else:
        run_simulation(
            text=args.text,
            approve=args.approve,
            use_llm=not args.offline,
            auto_apply_low_risk=args.auto_apply,
        )


if __name__ == "__main__":
    main()
