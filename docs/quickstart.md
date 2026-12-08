# BaySync Quickstart

## 1. Environment Setup
Activate the virtual environment and optionally configure `.env`:

```powershell
.\.venv\Scripts\Activate.ps1
Copy-Item .env.example .env
# Edit .env to set GEMINI_API_KEY (optional; offline fallback works with no key/internet)
```

## 2. Run Automated Tests
```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

## 3. Run the CLI Disruption Simulation
Runs the 09:15 scenario (`Suresh absent` + `clutch kit ETA 13:00`):
```powershell
.\.venv\Scripts\python.exe simulate.py --offline
# Add --approve to commit the proposed plan:
.\.venv\Scripts\python.exe simulate.py --offline --approve
```

## 4. Launch the Streamlit Dashboard
```powershell
.\.venv\Scripts\streamlit.exe run app.py
```
