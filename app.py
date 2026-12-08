"""Streamlit dashboard for BaySync — human-in-the-loop automotive service scheduler."""

from __future__ import annotations

from datetime import date, datetime

import networkx as nx
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from baysync.benchmark import run_benchmark_suite
from baysync.comms import compute_schedule_diffs, draft_communications
from baysync.models import Plan, ShopState, minutes_to_time, parse_time_to_minutes
from baysync.orchestrator import BaySyncOrchestrator, ProposalBundle, assess_proposal_risk
from baysync.ripple import analyze_ripple, build_dependency_graph
from baysync.store import StateStore

DEFAULT_PROMPT = "At 09:15 Suresh is absent all day and clutch kit ETA moved to 13:00"
LOW_RISK_PROMPT = "At 09:15 clutch kit ETA moved to 11:15"


def _slot_to_datetimes(start_hhmm: str, end_hhmm: str) -> tuple[datetime, datetime]:
    """Map HH:MM start/end onto a single reference day so shift bars align without overnight gaps."""
    base = date.today()
    s_h, s_m = map(int, start_hhmm.split(":"))
    e_h, e_m = map(int, end_hhmm.split(":"))
    return (
        datetime(base.year, base.month, base.day, s_h, s_m),
        datetime(base.year, base.month, base.day, e_h, e_m),
    )


def build_gantt_figure(state: ShopState, plan: Plan, title: str) -> go.Figure:
    """Build a Plotly Gantt timeline grouped by bay for *plan*."""
    jobs_by_id = {j.id: j for j in state.jobs}
    rows: list[dict[str, object]] = []

    ordered_slots = sorted(
        plan.assignments,
        key=lambda s: (s.day_offset, s.bay_id, s.start_time, s.job_id),
    )
    for slot in ordered_slots:
        job = jobs_by_id.get(slot.job_id)
        job_name = job.name if job else slot.job_id
        start_dt, end_dt = _slot_to_datetimes(slot.start_time, slot.end_time)
        day_label = "Today" if slot.day_offset == 0 else "Tomorrow"
        rows.append(
            {
                "Bay": f"{slot.bay_id} ({day_label})",
                "Job": f"{slot.job_id}: {job_name}",
                "Technician": slot.technician_id,
                "Status": slot.status,
                "Start": start_dt,
                "End": end_dt,
                "Window": f"{day_label} {slot.start_time}-{slot.end_time}",
            }
        )

    if not rows:
        fig = go.Figure()
        fig.update_layout(title=title, height=260)
        return fig

    df = pd.DataFrame(rows)
    bay_order = list(dict.fromkeys(r["Bay"] for r in rows))
    shift_start_dt, shift_end_dt = _slot_to_datetimes(plan.shift_start, plan.shift_end)
    min_start = min(shift_start_dt, *(r["Start"] for r in rows))
    max_end = max(shift_end_dt, *(r["End"] for r in rows))

    fig = px.timeline(
        df,
        x_start="Start",
        x_end="End",
        y="Bay",
        color="Technician",
        text="Job",
        hover_data=["Window", "Status"],
        category_orders={"Bay": bay_order},
        title=title,
    )
    fig.update_yaxes(autorange="reversed", title=None)
    fig.update_xaxes(
        range=[min_start, max_end],
        tickformat="%H:%M",
        title="Shift Time",
    )
    fig.update_traces(textposition="inside", insidetextanchor="middle")
    chart_height = max(260, 130 + 52 * len(bay_order))
    fig.update_layout(height=chart_height, margin=dict(l=20, r=20, t=45, b=20))
    return fig


def build_ripple_figure(graph: nx.DiGraph, impact_map: dict[str, str]) -> go.Figure:
    """Render the NetworkX job-dependency graph with Plotly."""
    if graph.number_of_nodes() == 0:
        fig = go.Figure(data=[go.Scatter(x=[], y=[]), go.Scatter(x=[], y=[])])
        fig.update_layout(title="Job & Part Dependency Graph", height=320)
        return fig

    pos = nx.spring_layout(graph, seed=42, k=1.2)
    edge_x: list[float | None] = []
    edge_y: list[float | None] = []
    annotations: list[dict[str, object]] = []

    for u, v in graph.edges():
        x0, y0 = pos[u]
        x1, y1 = pos[v]
        edge_x.extend([x0, x1, None])
        edge_y.extend([y0, y1, None])
        # Shorten arrowhead slightly so it lands cleanly at the node border.
        annotations.append(
            dict(
                ax=x0,
                ay=y0,
                x=x0 + 0.85 * (x1 - x0),
                y=y0 + 0.85 * (y1 - y0),
                xref="x",
                yref="y",
                axref="x",
                ayref="y",
                showarrow=True,
                arrowhead=2,
                arrowsize=1.1,
                arrowwidth=1.4,
                arrowcolor="#888",
            )
        )

    edge_trace = go.Scatter(
        x=edge_x,
        y=edge_y,
        line=dict(width=1.5, color="#888"),
        hoverinfo="none",
        mode="lines",
    )

    color_map = {"direct": "#d62728", "cascade": "#ff7f0e", "part": "#1f77b4", "unaffected": "#2ca02c"}
    node_x, node_y, node_label, node_hover, node_color = [], [], [], [], []
    for node_id, attrs in graph.nodes(data=True):
        x, y = pos[node_id]
        node_x.append(x)
        node_y.append(y)
        if attrs.get("kind") == "part":
            kind = "part"
            part = attrs.get("part")
            label = f"Part: {part.name}" if part else node_id
            hover = f"{label} (ETA {part.eta})" if part else node_id
        else:
            kind = impact_map.get(node_id, "unaffected")
            job = attrs.get("job")
            label = f"{node_id}: {job.name}" if job else node_id
            hover = f"{label} ({kind})"
        node_color.append(color_map.get(kind, "#2ca02c"))
        node_label.append(label)
        node_hover.append(hover)

    node_trace = go.Scatter(
        x=node_x,
        y=node_y,
        mode="markers+text",
        text=node_label,
        textposition="top center",
        hovertext=node_hover,
        hoverinfo="text",
        marker=dict(size=18, color=node_color, line=dict(width=1, color="#222")),
    )

    x_pad = max(0.25, 0.25 * (max(node_x) - min(node_x)))
    y_pad = max(0.25, 0.30 * (max(node_y) - min(node_y)))

    fig = go.Figure(data=[edge_trace, node_trace])
    fig.update_layout(
        title="Job & Part Dependency Graph",
        showlegend=False,
        annotations=annotations,
        height=350,
        margin=dict(l=15, r=15, t=42, b=20),
        xaxis=dict(
            range=[min(node_x) - x_pad, max(node_x) + x_pad],
            showgrid=False,
            zeroline=False,
            showticklabels=False,
        ),
        yaxis=dict(
            range=[min(node_y) - y_pad, max(node_y) + y_pad * 1.25],
            showgrid=False,
            zeroline=False,
            showticklabels=False,
        ),
    )
    return fig


def _render_markdown_table(rows: list[dict[str, object]], columns: list[tuple[str, str]]) -> None:
    """Render a clean GitHub-flavored Markdown table without requiring pyarrow."""
    if not rows:
        return
    headers = [label for _, label in columns]
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        cells = [str(row.get(key, "")).replace("|", "\\|").replace("\n", " ") for key, _ in columns]
        lines.append("| " + " | ".join(cells) + " |")
    st.markdown("\n".join(lines))


def main() -> None:
    st.set_page_config(page_title="BaySync Scheduler", layout="wide")
    st.title("BaySync — Multi-Agent Service Bay Scheduler")
    st.caption(
        "LLM parses input & drafts messages • OR-Tools CP-SAT decides the schedule • Service Manager approves"
    )

    flash = st.session_state.pop("flash_message", None)
    if flash is not None:
        level, msg = flash
        getattr(st, level)(msg)

    store = StateStore()
    orch = BaySyncOrchestrator(store=store)
    state = store.load()

    st.session_state.setdefault("disruption_text", DEFAULT_PROMPT)

    with st.sidebar:
        st.header("Controls")
        use_llm = st.checkbox("Use Gemini LLM (falls back offline if unset)", value=True)
        auto_apply_low_risk = st.checkbox(
            "Auto-apply low-risk shifts (<=30m, no deferrals/swaps)",
            value=True,
        )
        live_sync = st.checkbox(
            "Live API Sync (auto-refresh 2s)",
            value=False,
            help="Automatically refreshes when FastAPI (api.py) updates shop_state.json.",
        )
        if live_sync and store.state_path.exists():
            current_mtime = store.state_path.stat().st_mtime_ns
            st.session_state.setdefault("watched_mtime_ns", current_mtime)

            @st.fragment(run_every=2)
            def _watch_state_file() -> None:
                if store.state_path.exists():
                    latest_mtime = store.state_path.stat().st_mtime_ns
                    if latest_mtime != st.session_state.get("watched_mtime_ns"):
                        st.session_state["watched_mtime_ns"] = latest_mtime
                        st.session_state.pop("last_bundle", None)
                        st.rerun()

            _watch_state_file()
        else:
            st.session_state.pop("watched_mtime_ns", None)
        if st.button("Reset Demo to 09:00 Seed", width="stretch"):
            state = store.reset_to_seed()
            st.session_state.pop("last_bundle", None)
            st.session_state["flash_message"] = ("info", "Demo reset to 09:00 seed schedule.")
            st.rerun()

        st.divider()
        st.subheader("Report Disruption")
        if st.button("Load 09:15 Scenario Preset", width="stretch"):
            st.session_state["disruption_text"] = DEFAULT_PROMPT
        if st.button("Load Low-Risk Delay Preset", width="stretch"):
            st.session_state["disruption_text"] = LOW_RISK_PROMPT

        disruption_text = st.text_area(
            "Disruption message",
            key="disruption_text",
            height=100,
        )
        if st.button("Analyze Ripple & Propose Re-Plan", type="primary", width="stretch"):
            try:
                bundle: ProposalBundle = orch.propose_from_text(
                    disruption_text,
                    use_llm=use_llm,
                    auto_apply_low_risk=auto_apply_low_risk,
                )
                st.session_state["last_bundle"] = bundle
                if bundle.risk.auto_applied:
                    st.session_state["flash_message"] = (
                        "success",
                        f"Low-risk shift auto-applied ({bundle.proposed_plan.plan_id}): "
                        f"{bundle.comms.manager_summary}",
                    )
                st.rerun()
            except Exception as exc:
                st.error(f"Could not process disruption: {exc}")

    state = store.load()
    today_active = [a for a in state.active_plan.assignments if a.day_offset == 0]
    avail_techs = [t.name for t in state.technicians if t.available]

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Active Plan", state.active_plan.plan_id)
    c2.metric("Jobs Today (Active)", f"{len(today_active)}/{len(state.jobs)}")
    c3.metric(
        "Available Techs",
        f"{len(avail_techs)}/{len(state.technicians)}",
        delta=", ".join(avail_techs) or "None",
        delta_color="off",
    )
    c4.metric("Pending Approval", "Yes" if state.proposed_plan else "No")

    st.plotly_chart(
        build_gantt_figure(state, state.active_plan, f"Active Schedule ({state.active_plan.plan_id})"),
        width="stretch",
    )

    if state.proposed_plan is not None:
        bundle: ProposalBundle | None = st.session_state.get("last_bundle")
        events = StateStore._events_for_plan(state, state.proposed_plan.plan_id)

        graph, impacts = (
            (build_dependency_graph(state), bundle.impacts)
            if bundle is not None and bundle.proposed_plan.plan_id == state.proposed_plan.plan_id
            else analyze_ripple(state, events)
        )
        diffs = (
            bundle.diffs
            if bundle is not None and bundle.proposed_plan.plan_id == state.proposed_plan.plan_id
            else compute_schedule_diffs(state, state.proposed_plan)
        )
        risk = assess_proposal_risk(state, events, state.proposed_plan, diffs)
        comms = (
            bundle.comms
            if bundle is not None and bundle.proposed_plan.plan_id == state.proposed_plan.plan_id
            else draft_communications(state, events, impacts, state.proposed_plan, use_llm=False)
        )

        risk_summary = "; ".join(risk.reasons)
        st.warning(
            f"Approval Required ({risk.risk_level.upper()} RISK): {risk_summary}. "
            "Active schedule will NOT change until you approve."
        )

        if state.alternative_plans:
            st.subheader("Plan Options (Best + Alternatives)")
            alt_rows = [
                {
                    "option": alt.label,
                    "plan_id": alt.plan.plan_id,
                    "today": f"{alt.metrics.today_completed}/{alt.metrics.total_jobs} ({alt.metrics.completion_pct}%)",
                    "moves": alt.metrics.moves_count,
                    "idle_min": f"{alt.metrics.idle_bay_minutes}m",
                    "overtime": f"{alt.metrics.overtime_minutes}m",
                    "tardy": f"{alt.metrics.tardy_minutes}m",
                    "tradeoff": alt.description,
                }
                for alt in state.alternative_plans
            ]
            _render_markdown_table(
                alt_rows,
                [
                    ("option", "Option"),
                    ("plan_id", "Plan ID"),
                    ("today", "Same-Day"),
                    ("moves", "Moves"),
                    ("idle_min", "Idle Bay"),
                    ("overtime", "Overtime"),
                    ("tardy", "Tardiness"),
                    ("tradeoff", "Trade-Off"),
                ],
            )
            if len(state.alternative_plans) > 1:
                alt_ids = [alt.plan.plan_id for alt in state.alternative_plans]
                alt_labels = {
                    alt.plan.plan_id: f"{alt.label} ({alt.plan.plan_id})"
                    for alt in state.alternative_plans
                }
                current_idx = (
                    alt_ids.index(state.proposed_plan.plan_id)
                    if state.proposed_plan.plan_id in alt_ids
                    else 0
                )
                chosen_id = st.radio(
                    "Select candidate plan to inspect & stage",
                    options=alt_ids,
                    index=current_idx,
                    format_func=lambda pid: alt_labels.get(pid, pid),
                    horizontal=True,
                )
                if chosen_id != state.proposed_plan.plan_id and state.proposed_plan.plan_id in alt_ids:
                    orch.select_alternative(chosen_id)
                    st.session_state.pop("last_bundle", None)
                    st.rerun()

        st.plotly_chart(
            build_gantt_figure(
                state,
                state.proposed_plan,
                f"Proposed Schedule ({state.proposed_plan.plan_id} — Awaiting Approval)",
            ),
            width="stretch",
        )
        deferred_slots = [a for a in state.proposed_plan.assignments if a.day_offset > 0]
        if deferred_slots:
            jobs_by_id = {j.id: j for j in state.jobs}
            deferred_text = ", ".join(
                f"{a.job_id} ({jobs_by_id[a.job_id].name if a.job_id in jobs_by_id else a.job_id}: "
                f"Tomorrow {a.start_time}-{a.end_time}, {a.bay_id}, {a.technician_id})"
                for a in deferred_slots
            )
            st.caption(f"Deferred to Tomorrow: {deferred_text}")

        st.subheader("Schedule Diff")
        diff_rows = [d.model_dump() for d in diffs]
        _render_markdown_table(
            diff_rows,
            [
                ("job_id", "Job"),
                ("job_name", "Service"),
                ("change_kind", "Change"),
                ("old_slot", "Active Slot"),
                ("new_slot", "Proposed Slot"),
            ],
        )

        with st.expander("Manual Override (Edit Proposed Slot)", expanded=False):
            editable_jobs = [a.job_id for a in state.proposed_plan.assignments]
            if editable_jobs:
                jobs_by_id = {j.id: j for j in state.jobs}
                e_col1, e_col2, e_col3, e_col4, e_col5 = st.columns(5)
                sel_job_id = e_col1.selectbox("Job", editable_jobs, key="edit_job_id")
                cur_slot = state.proposed_plan.get_assignment(sel_job_id)
                bay_ids = [b.id for b in state.bays]
                tech_ids = [t.id for t in state.technicians]
                assert cur_slot is not None
                sel_bay = e_col2.selectbox(
                    "Bay",
                    bay_ids,
                    index=bay_ids.index(cur_slot.bay_id) if cur_slot.bay_id in bay_ids else 0,
                    key="edit_bay_id",
                )
                sel_tech = e_col3.selectbox(
                    "Technician",
                    tech_ids,
                    index=tech_ids.index(cur_slot.technician_id) if cur_slot.technician_id in tech_ids else 0,
                    key="edit_tech_id",
                )
                sel_start = e_col4.text_input("Start (HH:MM)", value=cur_slot.start_time, key="edit_start")
                sel_day = e_col5.selectbox(
                    "Day",
                    [0, 1],
                    index=min(1, cur_slot.day_offset),
                    format_func=lambda d: "Today" if d == 0 else "Tomorrow",
                    key="edit_day",
                )
                if st.button("Apply Manual Edit", width="stretch"):
                    try:
                        job_obj = jobs_by_id[sel_job_id]
                        new_s_min = parse_time_to_minutes(sel_start)
                        new_e_str = minutes_to_time(new_s_min + job_obj.duration_minutes)
                        edited_plan = state.proposed_plan.model_copy(deep=True)
                        for slot in edited_plan.assignments:
                            if slot.job_id == sel_job_id:
                                slot.bay_id = sel_bay
                                slot.technician_id = sel_tech
                                slot.start_time = minutes_to_time(new_s_min)
                                slot.end_time = new_e_str
                                slot.day_offset = sel_day
                                slot.status = "deferred" if sel_day > 0 else "scheduled"
                                break
                        edit_violations = orch.apply_manual_override(edited_plan, events)
                        if edit_violations:
                            st.error("Manual override violates hard rules: " + "; ".join(edit_violations))
                        else:
                            st.session_state.pop("last_bundle", None)
                            st.session_state["flash_message"] = (
                                "info",
                                f"Updated {sel_job_id} to {sel_bay}, {sel_tech} at {minutes_to_time(new_s_min)}.",
                            )
                            st.rerun()
                    except Exception as exc:
                        st.error(f"Invalid override input: {exc}")

        col_left, col_right = st.columns([1.05, 1.0], gap="large")
        with col_left:
            st.subheader("Ripple Impact Analysis")
            if impacts:
                impact_rows = [
                    {
                        "job_id": i.job_id,
                        "impact_type": i.impact_type.upper(),
                        "severity": i.severity,
                        "slack_lost": f"{i.slack_lost_minutes}m",
                        "reason": i.reason,
                    }
                    for i in impacts
                ]
                _render_markdown_table(
                    impact_rows,
                    [
                        ("job_id", "Job"),
                        ("impact_type", "Impact"),
                        ("severity", "Severity"),
                        ("slack_lost", "Slack Lost"),
                        ("reason", "Reason"),
                    ],
                )
            else:
                st.caption("No downstream ripple impacts detected.")
            impact_map = {i.job_id: i.impact_type for i in impacts}
            st.plotly_chart(build_ripple_figure(graph, impact_map), width="stretch")
            st.caption("Legend: Red = Direct Impact • Orange = Cascade • Blue = Part • Green = Unaffected")

        with col_right:
            st.subheader("Drafted Communications")
            st.info(f"Manager Summary ({comms.source}): {comms.manager_summary}")
            with st.expander("Customer SMS Drafts", expanded=True):
                if comms.customer_messages:
                    for jid, msg in comms.customer_messages.items():
                        st.markdown(f"**{jid}**: {msg}")
                else:
                    st.caption("No customer notifications needed.")
            with st.expander("Technician Dispatch Notices", expanded=True):
                if comms.technician_messages:
                    for tid, notice in comms.technician_messages.items():
                        st.markdown(f"**{tid}**: {notice}")
                else:
                    st.caption("No technician schedule changes.")

        btn_approve, btn_reject = st.columns(2)
        with btn_approve:
            if st.button("Approve & Commit Schedule", type="primary", width="stretch"):
                orch.approve(approved_by="Service Manager")
                st.session_state.pop("last_bundle", None)
                st.session_state["flash_message"] = ("success", "Schedule approved and committed!")
                st.rerun()
        with btn_reject:
            if st.button("Reject Proposal", width="stretch"):
                orch.reject(rejected_by="Service Manager")
                st.session_state.pop("last_bundle", None)
                st.session_state["flash_message"] = ("info", "Proposal rejected. Active schedule preserved.")
                st.rerun()

    with st.expander("KPI Benchmark vs. Manual FCFS Baseline", expanded=False):
        if st.button("Run 4-Disruption Benchmark Suite", width="stretch"):
            seed_state = store.seed_path.read_text(encoding="utf-8")
            st.session_state["benchmark_report"] = run_benchmark_suite(
                ShopState.model_validate_json(seed_state)
            )
        report = st.session_state.get("benchmark_report")
        if report is not None:
            k1, k2, k3, k4 = st.columns(4)
            k1.metric("Avg CP-SAT Solve Time", f"{report.avg_cpsat_solve_ms:.1f} ms", "Target < 2 min")
            k2.metric(
                "Same-Day Completion",
                f"{report.avg_baysync_completion_pct}%",
                f"{report.completion_gain_pct:+.1f} pp vs FCFS",
            )
            k3.metric(
                "Idle Bay Reduction",
                f"{report.idle_bay_reduction_pct:+.1f}%",
                f"{report.total_baysync_idle_min}m vs {report.total_baseline_idle_min}m",
            )
            k4.metric(
                "Overtime Reduction",
                f"{report.overtime_reduction_pct:+.1f}%",
                f"{report.total_baysync_overtime_min}m vs {report.total_baseline_overtime_min}m",
            )
            bench_rows = [
                {
                    "scenario": s.name,
                    "fcfs": f"{s.baseline_metrics.today_completed}/{s.baseline_metrics.total_jobs} ({s.baseline_metrics.completion_pct}%)",
                    "baysync": f"{s.baysync_metrics.today_completed}/{s.baysync_metrics.total_jobs} ({s.baysync_metrics.completion_pct}%)",
                    "idle": f"{s.baysync_metrics.idle_bay_minutes}m vs {s.baseline_metrics.idle_bay_minutes}m",
                    "tardy": f"{s.baysync_metrics.tardy_minutes}m vs {s.baseline_metrics.tardy_minutes}m",
                    "solve_ms": f"{s.baysync_metrics.solve_time_ms:.1f} ms",
                }
                for s in report.scenarios
            ]
            _render_markdown_table(
                bench_rows,
                [
                    ("scenario", "Scenario"),
                    ("fcfs", "Manual FCFS"),
                    ("baysync", "BaySync CP-SAT"),
                    ("idle", "Idle Bay (CP vs FCFS)"),
                    ("tardy", "Tardiness (CP vs FCFS)"),
                    ("solve_ms", "Solve Time"),
                ],
            )
        else:
            st.caption("Click 'Run 4-Disruption Benchmark Suite' to compare BaySync against a greedy manual FCFS baseline.")

    with st.expander("Audit Change Log"):
        if state.changelog:
            log_rows = [
                {
                    "Timestamp": c.timestamp,
                    "Action": c.action,
                    "Plan ID": c.plan_id,
                    "By": c.approved_by or "-",
                    "Summary": c.summary,
                }
                for c in reversed(state.changelog)
            ]
            _render_markdown_table(
                log_rows,
                [
                    ("Timestamp", "Timestamp"),
                    ("Action", "Action"),
                    ("Plan ID", "Plan ID"),
                    ("By", "By"),
                    ("Summary", "Summary"),
                ],
            )
        else:
            st.write("No changes recorded yet.")


if __name__ == "__main__":
    main()
