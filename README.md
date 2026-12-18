# Enterprise Hybrid Agentic Workflows Monorepo

A vendor-neutral reference monorepo implementing three hybrid (deterministic + agentic) enterprise workflows:
1. **`packages/facility-lease-readiness`**: Single-document lease extraction (<100K tokens) joined with certified building specs and deterministic electrical/clearance rules.
2. **`packages/construction-draw-auditor`**: Long-context (500K–2.5M tokens) cross-document reconciliation across master contracts, AIA pay apps, change orders, and sub-tier lien waivers.
3. **`packages/site-grid-triage-engine`**: Two-stage funnel combining SQL/DuckDB spatial hard-filtering with long-context (1M–3.5M tokens) zoning, water, and utility queue synthesis.

## Quickstart
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
pytest
```

## HITL workflow console

A registry-driven dashboard and workflow review screen for all three packages
(standard library HTTP server, no extra web framework):

```bash
PYTHONPATH=packages/hitl-console/src:packages/facility-lease-readiness/src:packages/construction-draw-auditor/src:packages/site-grid-triage-engine/src:shared/src \
  .venv/bin/python -m hitl_console --port 8080
```

Open http://127.0.0.1:8080. See [DEMO.md](DEMO.md) for a scripted walkthrough
across all three workflows. To add a workflow, implement an adapter in
`packages/hitl-console/src/hitl_console/workflows.py` and register it in
`default_adapters()` - the server and UI need no changes.
