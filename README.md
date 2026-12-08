# BaySync — Autonomous Appointment & Dispatch Orchestrator

BaySync is an event-driven, human-in-the-loop multi-agent scheduler for dealership service departments. It pairs **LLM intake & communications** (Gemini with offline deterministic fallbacks) with a **Google OR-Tools CP-SAT constraint solver** and a **Service Manager override gate**.

- **GitHub repository:** [Archana-0201/data-divas-baysync-service-orchestrator](https://github.com/Archana-0201/data-divas-baysync-service-orchestrator)
- **Live demo:** [data-divas-baysync.onrender.com](https://data-divas-baysync.onrender.com)

## Demo screenshots

| Dashboard overview | Approval required |
| --- | --- |
| ![BaySync dashboard with the initial schedule](demo-screenshots/01-dashboard-overview.png) | ![Disruption plan awaiting manager approval](demo-screenshots/02-approval-required.png) |

| Plan options | Schedule diff |
| --- | --- |
| ![Recommended and alternative schedule options](demo-screenshots/03-plan-options.png) | ![Job-by-job schedule changes](demo-screenshots/04-schedule-diff.png) |

| Ripple impact and drafted messages | Approval controls and audit log |
| --- | --- |
| ![Ripple analysis and drafted communications](demo-screenshots/05-ripple-and-messages.png) | ![Manager approval controls and audit history](demo-screenshots/06-approval-and-audit-log.png) |

| Low-risk delay scenario | Updated plan and pending approval |
| --- | --- |
| ![Low-risk part-delay scenario and audit log](demo-screenshots/07-low-risk-delay.png) | ![Updated schedule with a plan pending approval](demo-screenshots/08-updated-plan-and-pending-approval.png) |

## Architecture
1. **Intake Agent (`baysync/intake.py`)**: Converts free-text or webhook alerts (`tech_absent`, `part_delay`, `walk_in`, `no_show`) into structured `Event` models.
2. **Ripple Impact Engine (`baysync/ripple.py`)**: Traverses a NetworkX dependency graph (`bay_sequence`, `tech_sequence`, `part_dependency`) to rank affected jobs (`0–100`).
3. **Options & CP-SAT Solver (`baysync/options.py`, `baysync/optimiser.py`)**: Locks in-progress jobs and solves up to 3 valid schedule options (*Recommended*, *Minimal Disruption*, *Overtime Extension* / alternate trade-offs) honoring skills, bay types, part ETAs, no overlaps, and shift hours.
4. **Risk-Tiered Autonomy & Approval Gate (`baysync/orchestrator.py`, `baysync/store.py`)**: Auto-applies minor low-risk shifts (`<=30m`, no deferrals or technician swaps) when enabled, and holds high-risk plans for manager approval, alternative selection, or manual override.
5. **Comms & Benchmark (`baysync/comms.py`, `baysync/benchmark.py`)**: Drafts Manager Summaries, Customer SMS messages, and Technician Dispatch Notices; benchmarks BaySync CP-SAT against a greedy Manual FCFS baseline.
6. **Real-Time FastAPI + React (and Streamlit Fallback) (`api.py`, `frontend/`, `app.py`)**: Exposes REST + WebSocket (`/ws`) endpoints, a Vite/React dashboard (`frontend/`), and a Streamlit/Plotly dashboard (`app.py`).

## Quickstart

### 1. Setup Environment
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env  # Optional: add GEMINI_API_KEY (works offline if unset)
npm --prefix frontend install
```

### 2. Run Automated Tests & Production Frontend Build
```powershell
.\.venv\Scripts\python.exe -m pytest -v
npm --prefix frontend run build
```

### 3. Run Real-Time FastAPI + React (Recommended)
* **Terminal 1 (FastAPI + WebSocket + Static SPA):**
  ```powershell
  .\.venv\Scripts\python.exe -m uvicorn api:app --reload --port 8000
  ```
* **Terminal 2 (React Dev Server with HMR):**
  ```powershell
  npm --prefix frontend run dev
  ```
  * React dev UI: `http://127.0.0.1:5173`
  * Single-URL built UI (served directly by FastAPI after `npm run build`): `http://127.0.0.1:8000/`
  * Interactive Swagger docs: `http://127.0.0.1:8000/docs`
  * WebSocket live stream: `ws://127.0.0.1:8000/ws`

### 4. Alternative: Launch Streamlit Dashboard
```powershell
.\.venv\Scripts\python.exe -m streamlit run app.py
```
*(Enable **Live API Sync (auto-refresh 2s)** in the sidebar to see external FastAPI webhook updates appear automatically.)*

### 5. Run CLI Simulation & KPI Benchmark
```powershell
.\.venv\Scripts\python.exe simulate.py --offline
.\.venv\Scripts\python.exe simulate.py --benchmark
```

### 6. Deploy a public demo on Render
The repository includes a Dockerfile and `render.yaml` for a single FastAPI service
that builds and serves the React frontend. Connect the GitHub repository to Render
and create a Blueprint from `render.yaml`; the configured service uses the Free plan
and checks `/health`.

No environment variables are required for the offline demo. To enable Gemini, set
`GEMINI_API_KEY` in the Render service's environment settings; never commit `.env`
or a real key. `DATABASE_URL` is unset by default, so the service uses SQLite.

Render's Free web services have an ephemeral filesystem and spin down when idle.
SQLite demo changes can be lost when the service restarts, redeploys, or spins down,
and waking the service can take about a minute. Do not use this configuration for
production data or customer information. Persistent storage or a managed production
database may incur charges and must be configured separately.
