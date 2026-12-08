# BaySync Architecture

BaySync separates language understanding/drafting from mathematical scheduling and human authorization:

1. **Intake Agent (`baysync/intake.py`)**
   - Uses Gemini (`GEMINI_API_KEY` and `GEMINI_MODEL`, default `gemini-3.8-flash` from `.env`) or an offline regex/keyword parser to turn free-text disruption notes into structured `Event` objects (`tech_absent`, `part_delay`, `walk_in`, `no_show`).
   - Never creates or edits schedules.

2. **Ripple Analyzer (`baysync/ripple.py`)**
   - Builds a directed NetworkX dependency graph over the active plan (`bay_sequence`, `tech_sequence`, `part_dependency`).
   - Walks downstream from each event, labels jobs `direct` or `cascade`, and computes a `0–100` severity score from lost slack, priority, and deadline proximity.

3. **Options & CP-SAT Solver (`baysync/options.py`, `baysync/optimiser.py`)**
   - `compute_job_options` identifies feasible technicians, compatible bays, part availability times, and in-progress locked jobs.
   - OR-Tools CP-SAT (`solve_schedule`) alone decides the schedule using hard constraints (skills, bay types, part ETAs, `AddNoOverlap` per bay and technician, shift window `09:00–16:00`, or deferral to tomorrow `09:30`).

4. **Comms Agent (`baysync/comms.py`)**
   - Converts exact solver diffs into a manager summary and customer messages (via Gemini or offline templates).

5. **Approval Gate & State Store (`baysync/store.py`, `baysync/orchestrator.py`)**
   - Proposals are staged in `ShopState.proposed_plan` (`approved=False`).
   - `active_plan` and live technician/part state do not change until `approve_proposal()` is triggered by the Service Manager in `app.py` or `simulate.py`.
