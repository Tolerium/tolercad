# Contributing to TolerCAD

Thank you for helping harden TolerCAD (internal Python package `dana`), an open-source, deterministic CAD and FDM manufacturing engineer. TolerCAD prioritizes **deterministic geometry**, **strict tool-schema ceilings**, and **fail-closed verification**. PRs that bypass verification or mutate local-state contracts will be rejected.

---

## Ground Rules

1. **Do not commit local state** — `execution_jail/`, `agent_workspace/`, `freecad_output/`, `exports/`, `logs/`, `.env`, `settings.json`, and model weights are gitignored for a reason.
2. **Keep `DANA_HEADLESS=true` in automated runs** — never launch interactive FreeCAD GUI windows during tests or CI.
3. **Never execute arbitrary LLM-written FreeCAD scripts** — CAD mutations go through validated JSON IR compilation (`dana/plugins/freecad/ir.py`) and typed tool handlers.
4. **Respect architectural boundaries** — `dana/core/` must not add new imports into `dana/plugins/` or `dana/manufacturing/` (`scripts/ci/check_boundaries.py`), and touched files must not introduce dead code (`scripts/ci/check_dead_code_incremental.py`).
5. **Respect tool-schema token budgets** — keep the minimal profile `≤ 1,000` tokens (`≤ 977` target) and offline eval cloud turns `≤ 2,000` tokens.

---

## Code formatting

- Prefer **minimal diffs**: change only what the ticket or PR requires; avoid drive-by renames and cleanups.
- Match surrounding style (imports, typing, logging prefixes).
- Keep production paths fail-closed; do not weaken HITL approval gates.
- No secrets in source, tests, or docs.

---

## Local setup & unit tests

```bash
git clone https://github.com/tolerium/tolercad.git
cd tolercad
python -m venv .venv

# Windows (PowerShell)
.\.venv\Scripts\Activate.ps1

pip install -r requirements.txt
pip install -r requirements-dev.txt

# Full test suite (PowerShell on Windows: set PYTHONUTF8=0 for live FreeCAD tests)
$env:DANA_HEADLESS = "true"
$env:DANA_OS_DRY_RUN = "1"
$env:PYTHONUTF8 = "0"
pytest tests/

# Offline evals and Kobayashi Maru gauntlet
python scripts/run_offline_evals.py
python scripts/run_kobayashi_maru.py --mock --num-ctx 8192

# Architecture & dead-code CI gates
python scripts/ci/check_boundaries.py
python scripts/ci/check_dead_code_incremental.py
```

Entry point for a normal local dev run:

```bash
python start_dana.py
```

---

## Pull request process

1. Branch from `main`; keep commits focused.
2. Read [`ARCHITECTURE.md`](ARCHITECTURE.md) before changing core orchestration or CAD IR contracts.
3. Run the unit tests, offline evals, and CI gates locally (`pytest`, `run_offline_evals.py`, `check_boundaries.py`, `check_dead_code_incremental.py`).
4. For frontend or website changes, run `npm run build` (and `npm run test:e2e` in `frontend/`).
5. Open a PR against `main` with a short summary and verification output.

---

## Pull Request Checklist

- [ ] No secrets or local state files staged
- [ ] Unit tests added/updated for behavioral changes
- [ ] `pytest tests/` passes locally with 0 failures
- [ ] `scripts/run_offline_evals.py` passes `7/7` within the 2,000-token schema ceiling
- [ ] `scripts/ci/check_boundaries.py` and `scripts/ci/check_dead_code_incremental.py` pass
- [ ] Docs updated if behavior or contracts changed

---

## Security

See [`SECURITY.md`](SECURITY.md) for local privacy guarantees and private vulnerability reporting.

---

## Code of Conduct (engineering)

Prefer minimal diffs, explicit failure modes, and deterministic verification over silent fallbacks. Correctness and geometry integrity beat feature surface area.
