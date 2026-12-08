import React, { useEffect, useMemo, useState } from "react";
import { api, connectLiveSocket } from "./api";
import GanttTimeline from "./components/GanttTimeline";
import RippleGraph from "./components/RippleGraph";

const DEFAULT_SCENARIO = "At 09:15 Suresh is absent all day and clutch kit ETA moved to 13:00";
const LOW_RISK_SCENARIO = "At 09:15 clutch kit ETA moved to 11:15";

export default function App() {
  const [snapshot, setSnapshot] = useState(null);
  const [wsStatus, setWsStatus] = useState("connecting");
  const [disruptionText, setDisruptionText] = useState(DEFAULT_SCENARIO);
  const [useLlm, setUseLlm] = useState(true);
  const [autoApplyLowRisk, setAutoApplyLowRisk] = useState(true);
  const [busy, setBusy] = useState(false);
  const [flash, setFlash] = useState(null);
  const [benchmark, setBenchmark] = useState(null);
  const [showOverride, setShowOverride] = useState(false);

  // Manual override form state
  const [editJobId, setEditJobId] = useState("");
  const [editBayId, setEditBayId] = useState("B1");
  const [editTechId, setEditTechId] = useState("Arun");
  const [editStart, setEditStart] = useState("09:00");
  const [editDay, setEditDay] = useState(0);

  useEffect(() => {
    let active = true;
    api
      .getState()
      .then((snap) => {
        if (active) setSnapshot(snap);
      })
      .catch((err) => {
        if (active) setFlash({ type: "error", text: err.message });
      });

    const disconnect = connectLiveSocket({
      onStatus: setWsStatus,
      onEvent: (msg) => {
        if (msg?.data?.state) {
          setSnapshot(msg.data);
        }
      },
    });

    return () => {
      active = false;
      disconnect();
    };
  }, []);

  const state = snapshot?.state;
  const proposalView = snapshot?.proposal_view;

  useEffect(() => {
    const assignments = state?.proposed_plan?.assignments;
    if (assignments && assignments.length > 0) {
      const first = assignments.find((a) => a.job_id === editJobId) || assignments[0];
      setEditJobId(first.job_id);
      setEditBayId(first.bay_id);
      setEditTechId(first.technician_id);
      setEditStart(first.start_time);
      setEditDay(first.day_offset);
    }
  }, [state?.proposed_plan?.plan_id]);

  const changedJobIds = useMemo(() => {
    const ids = new Set();
    for (const d of proposalView?.diffs || []) {
      if (d.change_kind !== "unchanged") ids.add(d.job_id);
    }
    return ids;
  }, [proposalView]);

  async function handleReset() {
    setBusy(true);
    setFlash(null);
    try {
      const snap = await api.resetDemo();
      setSnapshot(snap);
      setFlash({ type: "info", text: "Demo reset to 09:00 seed schedule." });
    } catch (err) {
      setFlash({ type: "error", text: err.message });
    } finally {
      setBusy(false);
    }
  }

  async function handleSubmitDisruption(e) {
    e.preventDefault();
    if (!disruptionText.trim()) return;
    setBusy(true);
    setFlash(null);
    try {
      const res = await api.submitDisruption({
        text: disruptionText,
        use_llm: useLlm,
        auto_apply_low_risk: autoApplyLowRisk,
      });
      setSnapshot(res.snapshot);
      if (res.bundle?.risk?.auto_applied) {
        setFlash({
          type: "success",
          text: `Low-risk shift auto-applied (${res.bundle.proposed_plan.plan_id}): ${res.bundle.comms.manager_summary}`,
        });
      }
    } catch (err) {
      setFlash({ type: "error", text: err.message });
    } finally {
      setBusy(false);
    }
  }

  async function handleSelectAlternative(planId) {
    setBusy(true);
    setFlash(null);
    try {
      const snap = await api.selectAlternative(planId);
      setSnapshot(snap);
    } catch (err) {
      setFlash({ type: "error", text: err.message });
    } finally {
      setBusy(false);
    }
  }

  async function handleOverride(e) {
    e.preventDefault();
    setBusy(true);
    setFlash(null);
    try {
      const snap = await api.overrideSlot({
        job_id: editJobId,
        bay_id: editBayId,
        technician_id: editTechId,
        start_time: editStart,
        day_offset: Number(editDay),
      });
      setSnapshot(snap);
      setFlash({
        type: "info",
        text: `Updated ${editJobId} to ${editBayId}, ${editTechId} at ${editStart}.`,
      });
    } catch (err) {
      setFlash({ type: "error", text: `Manual override rejected: ${err.message}` });
    } finally {
      setBusy(false);
    }
  }

  async function handleApprove() {
    setBusy(true);
    setFlash(null);
    try {
      const snap = await api.approveProposal("Service Manager");
      setSnapshot(snap);
      setFlash({ type: "success", text: "Schedule approved and committed!" });
    } catch (err) {
      setFlash({ type: "error", text: err.message });
    } finally {
      setBusy(false);
    }
  }

  async function handleReject() {
    setBusy(true);
    setFlash(null);
    try {
      const snap = await api.rejectProposal("Service Manager", "Rejected by manager");
      setSnapshot(snap);
      setFlash({ type: "info", text: "Proposal rejected. Active schedule preserved." });
    } catch (err) {
      setFlash({ type: "error", text: err.message });
    } finally {
      setBusy(false);
    }
  }

  async function handleRunBenchmark() {
    setBusy(true);
    setFlash(null);
    try {
      const rep = await api.getBenchmark();
      setBenchmark(rep);
    } catch (err) {
      setFlash({ type: "error", text: err.message });
    } finally {
      setBusy(false);
    }
  }

  function handleSelectEditJob(jobId) {
    setEditJobId(jobId);
    const slot = state?.proposed_plan?.assignments.find((a) => a.job_id === jobId);
    if (slot) {
      setEditBayId(slot.bay_id);
      setEditTechId(slot.technician_id);
      setEditStart(slot.start_time);
      setEditDay(slot.day_offset);
    }
  }

  const todayActiveCount = state
    ? state.active_plan.assignments.filter((a) => a.day_offset === 0).length
    : 0;
  const availTechs = state ? state.technicians.filter((t) => t.available).map((t) => t.name) : [];
  const deferredSlots = state?.proposed_plan
    ? state.proposed_plan.assignments.filter((a) => a.day_offset > 0)
    : [];

  return (
    <div>
      <header className="topbar">
        <div>
          <h1 className="brand-title">BaySync — Autonomous Appointment & Dispatch Orchestrator</h1>
          <p className="brand-sub">
            LLM parses intake & drafts comms • OR-Tools CP-SAT decides schedules • Service Manager holds override
          </p>
        </div>
        <div className="topbar-right">
          {snapshot?.db_info?.driver && (
            <span className="ws-pill">
              DB: {snapshot.db_info.driver.toUpperCase()}
            </span>
          )}
          <span className="ws-pill">
            <span className={`ws-dot ${wsStatus}`} />
            Live Stream: {wsStatus}
          </span>
          <button className="btn btn-ghost" onClick={handleReset} disabled={busy}>
            Reset 09:00 Seed
          </button>
        </div>
      </header>

      <div className="layout">
        <aside className="sidebar">
          <div className="card">
            <h2 className="card-title">Controls</h2>
            <div className="stack-sm">
              <label className="checkbox-row">
                <input
                  type="checkbox"
                  checked={useLlm}
                  onChange={(e) => setUseLlm(e.target.checked)}
                />
                <span>Use Gemini LLM (falls back offline if unset)</span>
              </label>
              <label className="checkbox-row">
                <input
                  type="checkbox"
                  checked={autoApplyLowRisk}
                  onChange={(e) => setAutoApplyLowRisk(e.target.checked)}
                />
                <span>Auto-apply low-risk shifts (&le;30m, no deferrals/swaps)</span>
              </label>
              <button className="btn btn-full" onClick={handleReset} disabled={busy}>
                Reset Demo to 09:00 Seed
              </button>
            </div>
          </div>

          <div className="card">
            <h2 className="card-title">Report Disruption</h2>
            <form className="stack-sm" onSubmit={handleSubmitDisruption}>
              <button
                type="button"
                className="btn btn-full"
                onClick={() => setDisruptionText(DEFAULT_SCENARIO)}
              >
                Load 09:15 Scenario Preset
              </button>
              <button
                type="button"
                className="btn btn-full"
                onClick={() => setDisruptionText(LOW_RISK_SCENARIO)}
              >
                Load Low-Risk Delay Preset
              </button>
              <textarea
                className="textarea"
                rows={4}
                value={disruptionText}
                onChange={(e) => setDisruptionText(e.target.value)}
                placeholder="Describe tech absence, part delay, walk-in, or no-show..."
              />
              <button type="submit" className="btn btn-primary btn-full" disabled={busy}>
                {busy ? "Solving..." : "Analyze Ripple & Propose Re-Plan"}
              </button>
            </form>
          </div>
        </aside>

        <main className="main-col">
          {flash && <div className={`banner banner-${flash.type}`}>{flash.text}</div>}

          {!state ? (
            <div className="card">Loading workshop state from FastAPI...</div>
          ) : (
            <>
              <div className="kpi-grid">
                <div className="kpi-card">
                  <div className="kpi-label">Active Plan</div>
                  <div className="kpi-value">{state.active_plan.plan_id}</div>
                  <div className="kpi-sub">Approved live schedule</div>
                </div>
                <div className="kpi-card">
                  <div className="kpi-label">Jobs Today (Active)</div>
                  <div className="kpi-value">
                    {todayActiveCount}/{state.jobs.length}
                  </div>
                  <div className="kpi-sub">
                    Idle bay: {snapshot.active_metrics.idle_bay_minutes}m
                  </div>
                </div>
                <div className="kpi-card">
                  <div className="kpi-label">Available Techs</div>
                  <div className="kpi-value">
                    {availTechs.length}/{state.technicians.length}
                  </div>
                  <div className="kpi-sub">{availTechs.join(", ") || "None"}</div>
                </div>
                <div className="kpi-card">
                  <div className="kpi-label">Pending Approval</div>
                  <div className="kpi-value">{state.proposed_plan ? "Yes" : "No"}</div>
                  <div className="kpi-sub">
                    {state.proposed_plan ? state.proposed_plan.plan_id : "No staged plan"}
                  </div>
                </div>
              </div>

              <GanttTimeline
                title={`Active Schedule (${state.active_plan.plan_id})`}
                plan={state.active_plan}
                jobs={state.jobs}
              />

              {state.proposed_plan && proposalView && (
                <>
                  <div className="banner banner-warn">
                    <strong>Approval Required ({proposalView.risk.risk_level.toUpperCase()} RISK):</strong>{" "}
                    {proposalView.risk.reasons.join("; ")}. Active schedule will NOT change until you approve.
                  </div>

                  {state.alternative_plans?.length > 0 && (
                    <div className="card">
                      <h2 className="card-title">Plan Options (Best + Alternatives)</h2>
                      <div className="table-wrap">
                        <table className="data-table">
                          <thead>
                            <tr>
                              <th>Option</th>
                              <th>Plan ID</th>
                              <th>Same-Day</th>
                              <th>Moves</th>
                              <th>Idle Bay</th>
                              <th>Overtime</th>
                              <th>Tardiness</th>
                              <th>Trade-Off</th>
                            </tr>
                          </thead>
                          <tbody>
                            {state.alternative_plans.map((alt) => (
                              <tr key={alt.plan.plan_id}>
                                <td>
                                  <strong>{alt.label}</strong>
                                </td>
                                <td>
                                  <code>{alt.plan.plan_id}</code>
                                </td>
                                <td>
                                  {alt.metrics.today_completed}/{alt.metrics.total_jobs} (
                                  {alt.metrics.completion_pct}%)
                                </td>
                                <td>{alt.metrics.moves_count}</td>
                                <td>{alt.metrics.idle_bay_minutes}m</td>
                                <td>{alt.metrics.overtime_minutes}m</td>
                                <td>{alt.metrics.tardy_minutes}m</td>
                                <td>{alt.description}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>

                      {state.alternative_plans.length > 1 && (
                        <div className="option-pills">
                          {state.alternative_plans.map((alt) => {
                            const active = alt.plan.plan_id === state.proposed_plan.plan_id;
                            return (
                              <button
                                key={alt.plan.plan_id}
                                type="button"
                                className={`option-pill ${active ? "active" : ""}`}
                                onClick={() => handleSelectAlternative(alt.plan.plan_id)}
                                disabled={busy || active}
                              >
                                {alt.label} ({alt.plan.plan_id})
                              </button>
                            );
                          })}
                        </div>
                      )}
                    </div>
                  )}

                  <GanttTimeline
                    title={`Proposed Schedule (${state.proposed_plan.plan_id} — Awaiting Approval)`}
                    plan={state.proposed_plan}
                    jobs={state.jobs}
                    changedJobIds={changedJobIds}
                  />

                  {deferredSlots.length > 0 && (
                    <div className="muted">
                      Deferred to Tomorrow:{" "}
                      {deferredSlots
                        .map((a) => {
                          const j = state.jobs.find((x) => x.id === a.job_id);
                          return `${a.job_id} (${j ? j.name : a.job_id}: Tomorrow ${a.start_time}-${a.end_time}, ${a.bay_id}, ${a.technician_id})`;
                        })
                        .join(", ")}
                    </div>
                  )}

                  <div className="card">
                    <div className="card-title">
                      <span>Schedule Diff</span>
                      <button
                        type="button"
                        className="btn"
                        onClick={() => setShowOverride((v) => !v)}
                      >
                        {showOverride ? "Hide Manual Override" : "Manual Override (Edit Slot)"}
                      </button>
                    </div>
                    <div className="table-wrap">
                      <table className="data-table">
                        <thead>
                          <tr>
                            <th>Job</th>
                            <th>Service</th>
                            <th>Change</th>
                            <th>Active Slot</th>
                            <th>Proposed Slot</th>
                          </tr>
                        </thead>
                        <tbody>
                          {proposalView.diffs.map((d) => (
                            <tr key={d.job_id}>
                              <td>
                                <strong>{d.job_id}</strong>
                              </td>
                              <td>{d.job_name}</td>
                              <td>
                                <span className={`badge badge-${d.change_kind}`}>{d.change_kind}</span>
                              </td>
                              <td>{d.old_slot}</td>
                              <td>{d.new_slot}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>

                    {showOverride && (
                      <form
                        onSubmit={handleOverride}
                        style={{ marginTop: 14, paddingTop: 14, borderTop: "1px solid #e2e8f0" }}
                      >
                        <div className="override-grid">
                          <div>
                            <label className="muted">Job</label>
                            <select
                              className="select"
                              value={editJobId}
                              onChange={(e) => handleSelectEditJob(e.target.value)}
                            >
                              {state.proposed_plan.assignments.map((a) => (
                                <option key={a.job_id} value={a.job_id}>
                                  {a.job_id}
                                </option>
                              ))}
                            </select>
                          </div>
                          <div>
                            <label className="muted">Bay</label>
                            <select
                              className="select"
                              value={editBayId}
                              onChange={(e) => setEditBayId(e.target.value)}
                            >
                              {state.bays.map((b) => (
                                <option key={b.id} value={b.id}>
                                  {b.id} ({b.bay_type})
                                </option>
                              ))}
                            </select>
                          </div>
                          <div>
                            <label className="muted">Technician</label>
                            <select
                              className="select"
                              value={editTechId}
                              onChange={(e) => setEditTechId(e.target.value)}
                            >
                              {state.technicians.map((t) => (
                                <option key={t.id} value={t.id}>
                                  {t.id}
                                </option>
                              ))}
                            </select>
                          </div>
                          <div>
                            <label className="muted">Start (HH:MM)</label>
                            <input
                              className="input"
                              value={editStart}
                              onChange={(e) => setEditStart(e.target.value)}
                            />
                          </div>
                          <div>
                            <label className="muted">Day</label>
                            <select
                              className="select"
                              value={editDay}
                              onChange={(e) => setEditDay(Number(e.target.value))}
                            >
                              <option value={0}>Today</option>
                              <option value={1}>Tomorrow</option>
                            </select>
                          </div>
                        </div>
                        <div style={{ marginTop: 10 }}>
                          <button type="submit" className="btn" disabled={busy}>
                            Apply Manual Edit (Validated)
                          </button>
                        </div>
                      </form>
                    )}
                  </div>

                  <div className="two-col">
                    <div className="card stack-sm">
                      <h2 className="card-title">Ripple Impact Analysis</h2>
                      {proposalView.impacts.length > 0 ? (
                        <div className="table-wrap">
                          <table className="data-table">
                            <thead>
                              <tr>
                                <th>Job</th>
                                <th>Impact</th>
                                <th>Severity</th>
                                <th>Slack Lost</th>
                                <th>Reason</th>
                              </tr>
                            </thead>
                            <tbody>
                              {proposalView.impacts.map((imp) => (
                                <tr key={imp.job_id}>
                                  <td>
                                    <strong>{imp.job_id}</strong>
                                  </td>
                                  <td>
                                    <span className={`badge badge-${imp.impact_type}`}>
                                      {imp.impact_type}
                                    </span>
                                  </td>
                                  <td>{imp.severity}</td>
                                  <td>{imp.slack_lost_minutes}m</td>
                                  <td>{imp.reason}</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      ) : (
                        <p className="muted">No downstream ripple impacts detected.</p>
                      )}
                      <RippleGraph graph={proposalView.graph} />
                    </div>

                    <div className="card stack-sm">
                      <h2 className="card-title">Drafted Communications</h2>
                      <div className="banner banner-info">
                        <strong>Manager Summary ({proposalView.comms.source}):</strong>{" "}
                        {proposalView.comms.manager_summary}
                      </div>

                      <div>
                        <div className="muted" style={{ fontWeight: 700, marginBottom: 6 }}>
                          Customer SMS Drafts
                        </div>
                        <div className="comm-list">
                          {Object.entries(proposalView.comms.customer_messages || {}).map(
                            ([jid, msg]) => (
                              <div key={jid} className="comm-box">
                                <strong>{jid}:</strong> {msg}
                              </div>
                            )
                          )}
                        </div>
                      </div>

                      <div>
                        <div className="muted" style={{ fontWeight: 700, marginBottom: 6 }}>
                          Technician Dispatch Notices
                        </div>
                        <div className="comm-list">
                          {Object.entries(proposalView.comms.technician_messages || {}).map(
                            ([tid, notice]) => (
                              <div key={tid} className="comm-box">
                                <strong>{tid}:</strong> {notice}
                              </div>
                            )
                          )}
                        </div>
                      </div>
                    </div>
                  </div>

                  <div className="action-row">
                    <button
                      type="button"
                      className="btn btn-approve"
                      onClick={handleApprove}
                      disabled={busy}
                    >
                      Approve & Commit Schedule
                    </button>
                    <button
                      type="button"
                      className="btn btn-danger"
                      onClick={handleReject}
                      disabled={busy}
                    >
                      Reject Proposal
                    </button>
                  </div>
                </>
              )}

              <div className="card">
                <div className="card-title">
                  <span>KPI Benchmark vs. Manual FCFS Baseline</span>
                  <button
                    type="button"
                    className="btn"
                    onClick={handleRunBenchmark}
                    disabled={busy}
                  >
                    Run 4-Disruption Benchmark Suite
                  </button>
                </div>

                {benchmark ? (
                  <div className="stack-sm">
                    <div className="kpi-grid">
                      <div className="kpi-card">
                        <div className="kpi-label">Avg CP-SAT Solve Time</div>
                        <div className="kpi-value">{benchmark.avg_cpsat_solve_ms.toFixed(1)} ms</div>
                        <div className="kpi-sub">Target &lt; 2 min</div>
                      </div>
                      <div className="kpi-card">
                        <div className="kpi-label">Same-Day Completion</div>
                        <div className="kpi-value">{benchmark.avg_baysync_completion_pct}%</div>
                        <div className="kpi-sub">
                          {benchmark.completion_gain_pct >= 0 ? "+" : ""}
                          {benchmark.completion_gain_pct.toFixed(1)} pp vs FCFS
                        </div>
                      </div>
                      <div className="kpi-card">
                        <div className="kpi-label">Idle Bay Reduction</div>
                        <div className="kpi-value">{benchmark.idle_bay_reduction_pct.toFixed(1)}%</div>
                        <div className="kpi-sub">
                          {benchmark.total_baysync_idle_min}m vs {benchmark.total_baseline_idle_min}m
                        </div>
                      </div>
                      <div className="kpi-card">
                        <div className="kpi-label">Overtime Reduction</div>
                        <div className="kpi-value">{benchmark.overtime_reduction_pct.toFixed(1)}%</div>
                        <div className="kpi-sub">
                          {benchmark.total_baysync_overtime_min}m vs {benchmark.total_baseline_overtime_min}m
                        </div>
                      </div>
                    </div>

                    <div className="table-wrap">
                      <table className="data-table">
                        <thead>
                          <tr>
                            <th>Scenario</th>
                            <th>Manual FCFS</th>
                            <th>BaySync CP-SAT</th>
                            <th>Idle Bay (CP vs FCFS)</th>
                            <th>Tardiness (CP vs FCFS)</th>
                            <th>Solve Time</th>
                          </tr>
                        </thead>
                        <tbody>
                          {benchmark.scenarios.map((sc) => (
                            <tr key={sc.name}>
                              <td>{sc.name}</td>
                              <td>
                                {sc.baseline_metrics.today_completed}/{sc.baseline_metrics.total_jobs} (
                                {sc.baseline_metrics.completion_pct}%)
                              </td>
                              <td>
                                {sc.baysync_metrics.today_completed}/{sc.baysync_metrics.total_jobs} (
                                {sc.baysync_metrics.completion_pct}%)
                              </td>
                              <td>
                                {sc.baysync_metrics.idle_bay_minutes}m vs{" "}
                                {sc.baseline_metrics.idle_bay_minutes}m
                              </td>
                              <td>
                                {sc.baysync_metrics.tardy_minutes}m vs{" "}
                                {sc.baseline_metrics.tardy_minutes}m
                              </td>
                              <td>{sc.baysync_metrics.solve_time_ms.toFixed(1)} ms</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                ) : (
                  <p className="muted">
                    Click &ldquo;Run 4-Disruption Benchmark Suite&rdquo; to compare BaySync CP-SAT against a greedy manual FCFS baseline.
                  </p>
                )}
              </div>

              <div className="card">
                <h2 className="card-title">Audit Change Log</h2>
                {state.changelog?.length > 0 ? (
                  <div className="table-wrap">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>Timestamp</th>
                          <th>Action</th>
                          <th>Plan ID</th>
                          <th>By</th>
                          <th>Summary</th>
                        </tr>
                      </thead>
                      <tbody>
                        {[...state.changelog].reverse().map((c, idx) => (
                          <tr key={`${c.plan_id}-${c.action}-${idx}`}>
                            <td>{c.timestamp}</td>
                            <td>
                              <strong>{c.action}</strong>
                            </td>
                            <td>
                              <code>{c.plan_id}</code>
                            </td>
                            <td>{c.approved_by || "-"}</td>
                            <td>{c.summary}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <p className="muted">No changes recorded yet.</p>
                )}
              </div>
            </>
          )}
        </main>
      </div>
    </div>
  );
}
