import React, { useMemo } from "react";

const NODE_COLORS = {
  direct: "#dc2626",
  cascade: "#ea580c",
  part: "#2563eb",
  unaffected: "#16a34a",
};

export default function RippleGraph({ graph }) {
  const layout = useMemo(() => {
    if (!graph || !graph.nodes || graph.nodes.length === 0) {
      return { nodes: [], edges: [], width: 640, height: 320 };
    }

    const inDeg = new Map();
    const adj = new Map();
    for (const n of graph.nodes) {
      inDeg.set(n.id, 0);
      adj.set(n.id, []);
    }
    for (const e of graph.edges || []) {
      if (adj.has(e.source) && inDeg.has(e.target)) {
        adj.get(e.source).push(e.target);
        inDeg.set(e.target, inDeg.get(e.target) + 1);
      }
    }

    // Compute topological depth so left-to-right flow has clean spacing
    const depth = new Map();
    const queue = [];
    for (const n of graph.nodes) {
      if (n.kind === "part") {
        depth.set(n.id, 0);
      }
      if (inDeg.get(n.id) === 0) {
        queue.push(n.id);
        if (!depth.has(n.id)) depth.set(n.id, 1);
      }
    }

    while (queue.length > 0) {
      const curr = queue.shift();
      const d = depth.get(curr) ?? 1;
      for (const nxt of adj.get(curr) || []) {
        depth.set(nxt, Math.max(depth.get(nxt) ?? 1, d + 1));
        inDeg.set(nxt, inDeg.get(nxt) - 1);
        if (inDeg.get(nxt) === 0) queue.push(nxt);
      }
    }

    for (const n of graph.nodes) {
      if (!depth.has(n.id)) depth.set(n.id, 1);
    }

    const columns = new Map();
    for (const n of graph.nodes) {
      const col = depth.get(n.id);
      if (!columns.has(col)) columns.set(col, []);
      columns.get(col).push(n);
    }

    const colKeys = [...columns.keys()].sort((a, b) => a - b);
    const maxRows = Math.max(1, ...[...columns.values()].map((c) => c.length));
    const width = Math.max(560, colKeys.length * 165 + 60);
    const height = Math.max(260, maxRows * 74 + 40);

    const coords = new Map();
    colKeys.forEach((colKey, colIdx) => {
      const items = columns.get(colKey);
      const x = 85 + colIdx * ((width - 170) / Math.max(1, colKeys.length - 1));
      const yStep = height / (items.length + 1);
      items.forEach((node, rowIdx) => {
        coords.set(node.id, { ...node, x, y: yStep * (rowIdx + 1) });
      });
    });

    const positionedNodes = [...coords.values()];
    const positionedEdges = (graph.edges || [])
      .map((e) => {
        const s = coords.get(e.source);
        const t = coords.get(e.target);
        if (!s || !t) return null;
        return { ...e, x1: s.x, y1: s.y, x2: t.x, y2: t.y };
      })
      .filter(Boolean);

    return { nodes: positionedNodes, edges: positionedEdges, width, height };
  }, [graph]);

  if (layout.nodes.length === 0) {
    return <p className="muted">No dependency nodes to display.</p>;
  }

  return (
    <div>
      <svg
        viewBox={`0 0 ${layout.width} ${layout.height}`}
        style={{ width: "100%", height: "auto", background: "#f8fafc", borderRadius: 10, border: "1px solid #e2e8f0" }}
      >
        <defs>
          <marker
            id="ripple-arrow"
            viewBox="0 0 10 10"
            refX="9"
            refY="5"
            markerWidth="6"
            markerHeight="6"
            orient="auto-start-reverse"
          >
            <path d="M 0 1 L 10 5 L 0 9 z" fill="#64748b" />
          </marker>
        </defs>

        {layout.edges.map((e, i) => {
          const dx = e.x2 - e.x1;
          const dy = e.y2 - e.y1;
          const dist = Math.hypot(dx, dy) || 1;
          const pad = 16;
          const sx = e.x1 + (dx / dist) * pad;
          const sy = e.y1 + (dy / dist) * pad;
          const tx = e.x2 - (dx / dist) * (pad + 3);
          const ty = e.y2 - (dy / dist) * (pad + 3);
          return (
            <line
              key={`${e.source}-${e.target}-${i}`}
              x1={sx}
              y1={sy}
              x2={tx}
              y2={ty}
              stroke="#94a3b8"
              strokeWidth="1.8"
              markerEnd="url(#ripple-arrow)"
            >
              <title>{`${e.source} -> ${e.target} (${e.relations.join(", ")})`}</title>
            </line>
          );
        })}

        {layout.nodes.map((n) => {
          const fill = NODE_COLORS[n.impact_type] || "#16a34a";
          return (
            <g key={n.id} transform={`translate(${n.x}, ${n.y})`}>
              <circle r="13" fill={fill} stroke="#0f172a" strokeWidth="1.5">
                <title>{`${n.label} (${n.impact_type})`}</title>
              </circle>
              <text
                y="-19"
                textAnchor="middle"
                fontSize="11.5"
                fontWeight="600"
                fill="#0f172a"
              >
                {n.label}
              </text>
            </g>
          );
        })}
      </svg>

      <div className="gantt-legend">
        <span className="legend-item">
          <span className="legend-swatch" style={{ backgroundColor: NODE_COLORS.direct }} />
          Direct Impact
        </span>
        <span className="legend-item">
          <span className="legend-swatch" style={{ backgroundColor: NODE_COLORS.cascade }} />
          Cascade
        </span>
        <span className="legend-item">
          <span className="legend-swatch" style={{ backgroundColor: NODE_COLORS.part }} />
          Part Dependency
        </span>
        <span className="legend-item">
          <span className="legend-swatch" style={{ backgroundColor: NODE_COLORS.unaffected }} />
          Unaffected
        </span>
      </div>
    </div>
  );
}
