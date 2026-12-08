const API_BASE = (import.meta.env.VITE_API_URL || "").replace(/\/$/, "");

function getWsUrl() {
  if (import.meta.env.VITE_WS_URL) {
    return import.meta.env.VITE_WS_URL;
  }
  if (API_BASE) {
    return API_BASE.replace(/^http/, "ws") + "/ws";
  }
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${window.location.host}/ws`;
}

async function request(path, options = {}) {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const text = await res.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { detail: text };
  }
  if (!res.ok) {
    const detail = data?.detail;
    const msg = Array.isArray(detail) ? detail.join("; ") : detail || `Request failed (${res.status})`;
    throw new Error(msg);
  }
  return data;
}

export const api = {
  getState: () => request("/api/state"),
  resetDemo: () => request("/api/reset", { method: "POST" }),
  submitDisruption: (payload) =>
    request("/api/disruptions", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  selectAlternative: (plan_id) =>
    request("/api/proposal/select", {
      method: "POST",
      body: JSON.stringify({ plan_id }),
    }),
  overrideSlot: (payload) =>
    request("/api/proposal/override", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  approveProposal: (approved_by = "Service Manager") =>
    request("/api/proposal/approve", {
      method: "POST",
      body: JSON.stringify({ approved_by }),
    }),
  rejectProposal: (rejected_by = "Service Manager", reason = "Rejected by manager") =>
    request("/api/proposal/reject", {
      method: "POST",
      body: JSON.stringify({ rejected_by, reason }),
    }),
  getBenchmark: () => request("/api/benchmark"),
};

export function connectLiveSocket({ onEvent, onStatus }) {
  let ws = null;
  let closedByUser = false;
  let reconnectTimer = null;
  let pingTimer = null;

  function connect() {
    if (closedByUser) return;
    onStatus("connecting");
    ws = new WebSocket(getWsUrl());

    ws.onopen = () => {
      onStatus("connected");
      pingTimer = window.setInterval(() => {
        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.send("ping");
        }
      }, 25000);
    };

    ws.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        onEvent(msg);
      } catch {
        // Ignore malformed frames
      }
    };

    ws.onclose = () => {
      if (pingTimer) window.clearInterval(pingTimer);
      if (closedByUser) return;
      onStatus("reconnecting");
      reconnectTimer = window.setTimeout(connect, 2500);
    };

    ws.onerror = () => {
      ws.close();
    };
  }

  connect();

  return () => {
    closedByUser = true;
    if (pingTimer) window.clearInterval(pingTimer);
    if (reconnectTimer) window.clearTimeout(reconnectTimer);
    if (ws) ws.close();
  };
}
