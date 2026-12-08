import React from "react";

const TECH_COLORS = {
  Arun: "#0f766e",
  Meena: "#2563eb",
  Suresh: "#ea580c",
};

function toMinutes(hhmm) {
  const [h, m] = hhmm.split(":").map(Number);
  return h * 60 + m;
}

function toHHMM(mins) {
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`;
}

export default function GanttTimeline({ title, plan, jobs, changedJobIds }) {
  if (!plan || !plan.assignments) return null;

  const jobsById = Object.fromEntries((jobs || []).map((j) => [j.id, j]));
  const shiftStart = toMinutes(plan.shift_start || "09:00");
  let minStart = shiftStart;
  let maxEnd = toMinutes(plan.shift_end || "16:00");

  for (const a of plan.assignments) {
    minStart = Math.min(minStart, toMinutes(a.start_time));
    maxEnd = Math.max(maxEnd, toMinutes(a.end_time));
  }
  const totalSpan = Math.max(60, maxEnd - minStart);

  // Group assignments into deterministic bay+day rows
  const sorted = [...plan.assignments].sort((a, b) => {
    if (a.day_offset !== b.day_offset) return a.day_offset - b.day_offset;
    if (a.bay_id !== b.bay_id) return a.bay_id.localeCompare(b.bay_id);
    return toMinutes(a.start_time) - toMinutes(b.start_time);
  });

  const rowsMap = new Map();
  for (const slot of sorted) {
    const dayLabel = slot.day_offset === 0 ? "Today" : "Tomorrow";
    const rowKey = `${slot.day_offset}-${slot.bay_id}`;
    if (!rowsMap.has(rowKey)) {
      rowsMap.set(rowKey, {
        label: `${slot.bay_id} (${dayLabel})`,
        slots: [],
      });
    }
    rowsMap.get(rowKey).slots.push(slot);
  }

  const ticks = [];
  for (let m = Math.ceil(minStart / 60) * 60; m <= maxEnd; m += 60) {
    ticks.push({
      label: toHHMM(m),
      pct: ((m - minStart) / totalSpan) * 100,
    });
  }

  const techsPresent = [...new Set(sorted.map((s) => s.technician_id))];

  return (
    <div className="card">
      <div className="card-title">
        <span>{title}</span>
        <span className="muted">
          {plan.shift_start}–{plan.shift_end}
        </span>
      </div>

      <div className="gantt-wrap">
        <div className="gantt-header">
          <div>Bay / Day</div>
          <div className="gantt-ticks">
            {ticks.map((t) => (
              <span key={t.label} className="gantt-tick" style={{ left: `${t.pct}%` }}>
                {t.label}
              </span>
            ))}
          </div>
        </div>

        {[...rowsMap.values()].map((row) => (
          <div key={row.label} className="gantt-row">
            <div className="gantt-bay">{row.label}</div>
            <div className="gantt-track">
              {ticks.map((t) => (
                <div key={t.label} className="gantt-gridline" style={{ left: `${t.pct}%` }} />
              ))}
              {row.slots.map((slot) => {
                const sMin = toMinutes(slot.start_time);
                const eMin = toMinutes(slot.end_time);
                const leftPct = ((sMin - minStart) / totalSpan) * 100;
                const widthPct = ((eMin - sMin) / totalSpan) * 100;
                const job = jobsById[slot.job_id];
                const jobName = job ? job.name : slot.job_id;
                const color = TECH_COLORS[slot.technician_id] || "#475569";
                const isChanged = changedJobIds && changedJobIds.has(slot.job_id);
                const dayLabel = slot.day_offset === 0 ? "Today" : "Tomorrow";
                const tooltip = `${slot.job_id}: ${jobName} | ${slot.technician_id} | ${dayLabel} ${slot.start_time}-${slot.end_time} (${slot.status})`;

                return (
                  <div
                    key={`${slot.job_id}-${slot.bay_id}`}
                    className={`gantt-bar ${isChanged ? "changed" : ""}`}
                    style={{
                      left: `${leftPct}%`,
                      width: `${widthPct}%`,
                      backgroundColor: color,
                    }}
                    title={tooltip}
                  >
                    <span>
                      {slot.job_id}: {jobName}
                    </span>
                    <span style={{ opacity: 0.85, fontSize: "0.7rem" }}>
                      {slot.status === "in_progress" ? "LOCKED" : slot.technician_id}
                    </span>
                  </div>
                );
              })}
            </div>
          </div>
        ))}
      </div>

      <div className="gantt-legend">
        {techsPresent.map((tech) => (
          <span key={tech} className="legend-item">
            <span
              className="legend-swatch"
              style={{ backgroundColor: TECH_COLORS[tech] || "#475569" }}
            />
            {tech}
          </span>
        ))}
        {changedJobIds && changedJobIds.size > 0 && (
          <span className="legend-item">
            <span
              className="legend-swatch"
              style={{ backgroundColor: "transparent", border: "2px solid #facc15" }}
            />
            Modified by BaySync
          </span>
        )}
      </div>
    </div>
  );
}
