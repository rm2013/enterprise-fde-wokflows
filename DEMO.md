# HITL Workflow Console - Demo Guide

A scripted walkthrough of the human-in-the-loop review console across the three
workflows: facility lease readiness, construction draw audit and site-grid
triage. Every step below uses seed data that ships with the console, so the
demo is repeatable.

## Before the demo

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env      # optional: model routing is display-only in the console
pytest -q                # confirm the suite is green
```

Start the console from the repo root:

```bash
PYTHONPATH=packages/hitl-console/src:packages/facility-lease-readiness/src:packages/construction-draw-auditor/src:packages/site-grid-triage-engine/src:shared/src \
  .venv/bin/python -m hitl_console --port 8080
```

Open http://127.0.0.1:8080. `--host` and `--port` are the only options.

The case store is in-memory: **restart the server to reset the demo** after
resolving cases.

## The 60-second tour

- **Left queue (Workflow cases):** one shared shell serving all three domains.
  Each card shows the workflow, a single status pill and a two-line summary
  (`12/14 checks passed • 2 variances`).
- **Detail header:** case id, workflow, last update, a routing pill
  (`Routed: STANDARD · <model> · ~201 tokens`) and the case status badge.
- **Decision row:** the workflow outcome (`HOLD_EXCEPTION`, `READY`,
  `NO_VIABLE_PARCELS`, ...) with blocker or flag pills.
- **KPI cards:** the deterministic math output (amps, clear height, money).
- **Findings table:** rule id, status, severity, message, EXPECTED vs OBSERVED.
  Exceptions sort to the top unless the workflow supplies a domain reading
  order (Site Triage ranks Stage 2 winners above Stage 1 rejects); the toggle
  switches between `Exceptions only (n)` and `All checks (m)`. Clicking any row
  with a citation opens the slide-over evidence drawer.

- **Evidence drawer:** document viewer header
  (`LEASE-ORD-104.pdf • Page 42 • Exhibit B`), an embedded PDF of the cited
  page with the verbatim span highlighted in amber (and the extracted text as
  a fallback below), plus - on NEEDS_HITL cases - editable extracted fields
  with `Confirm Ground Truth & Re-Run Rules`.
- **RFIs:** missing fields requested from the submitter, with page-level
  evidence when available.
- **Audit trail:** timestamped state transitions.
- **Actions:** resolve (re-runs the engine), approve, reject. Deterministic
  auto-rejections are read-only.

## Scripted demo (about 10 minutes)

### 1. Abstention over hallucination - `fac-003`

Low-confidence extraction: 0.84 against the 0.85 threshold, escalated as a
BLOCKER.

1. Open `EV readiness - low confidence extraction`.
2. Show the `EXTRACTION-CONFIDENCE` row and the RFI (`verified_extraction`).
3. Click `Inspect Source & Verify`, or click the row itself, to open the
   evidence drawer: `LEASE-ORD-104.pdf • Page 1 • Extraction Summary` with the
   confidence line highlighted in amber.
4. Enter `0.95` as the confirmed extraction confidence and click
   `Confirm Ground Truth & Re-Run Rules`.
5. The case flips to **APPROVED** (`READY`) and the audit trail gains a
   timestamped `VERIFIED_CITATION by Lead FDE on Page 1` event.

Talking point: the model output is gated, not trusted; a human verifies against
the cited source before anything is approved.

### 2. Missing data is never guessed - `fac-001`

1. Open `EV readiness - missing panel rating`.
2. Point at `PANEL-CAPACITY` (`MISSING_DATA`, BLOCKER) and the structured RFI.
3. Click `Provide Certified Panel Amps`, enter `250`, submit.
4. The panel KPI fills in and the case flips to **APPROVED**.

Talking point: `None` upstream stays `None`; the system asks for the value
instead of inferring it.

### 3. Decimal financial precision - `draw-003`

Retainage mismatch: G702 says 11,500 but the 10% contract rate and the G703
line sum both say 11,000.

1. Open `Draw 3 - retainage mismatch`.
2. Show `HOLD_EXCEPTION • 2 BLOCKERS`, the currency-formatted KPIs and the two
   red rows sorted above the 12 passing checks.
3. Toggle `All checks (14)` to show the full G702/G703 sweep, then back.
4. Click `Request Revised G702 / Override Retainage`, enter `11000`, submit.
5. Case flips to **APPROVED**.

Talking point: money is exact `Decimal` math, and every check shows its
expected and observed value.

### 4. Cross-draw continuity - `draw-001`

1. Open `Draw 3 - missing prior lien waiver`.
2. Show the `LIEN-WAIVER-CONTINUITY` blocker for SUB-1 (paid 20,000 in Draw 2,
   no unconditional waiver in Draw 3).
3. Click `Request Missing Lien Waiver` - no value to type; the waiver is
   generated from the prior draw - and submit.
4. Case flips to **APPROVED**.

Talking point: the audit reconciles across documents and draws, not just within
one pay app.

### 5. The two-stage funnel - `site-001`

1. Open `Parcel shortlist - mixed batch`: status **NEEDS_HITL** and the
   routing pill reads
   `Routed: LONG_CONTEXT • subq-savant-1.4 • ~1,240,000 tokens` (the packed
   zoning/water/utility corpus), against `STANDARD` on the lease case.
2. The surviving parcels come first: P-1 (powered shell, EXPECTED
   `>= 20 ac, <= 24 mo grid, water ok` vs OBSERVED
   `25 mo grid (15 MW bridge), closed-loop cooling`) and P-2 (infill hub,
   EXPECTED `>= 20 ac for DC, <= 36 mo lease` vs OBSERVED
   `12 ac (<20 ac DC min), 0 MW bridge`).
3. The rejected parcel sits last: EXPECTED
   (`>= 10.0 ac, <= 36 mo lease, <= 3.0 mi`) vs OBSERVED
   (`9 ac, 12 mo lease, 1.0 mi`), and the flag reads
   `1_STAGE1_FILTERED` (one parcel, not the whole batch).
4. Click `Approve Shortlist`: the case flips to **APPROVED** and the audit
   trail gains an `APPROVED by Lead FDE` entry with your note.

Talking point: DuckDB hard filters run before any power model or LLM; only
survivors reach Stage 2.

### 6. Deterministic auto-rejection - `site-002`

1. Open `Parcel shortlist - nothing viable`.
2. Note the **AUTO_REJECTED** status and the read-only footer: no approve or
   reject buttons, since no parcel ever reached Stage 2.

Talking point: a fully failed batch costs zero human or model cycles; HITL is
reserved for cases that actually need judgement.

## UI element to architecture principle

| UI element | Principle |
|---|---|
| EXPECTED / OBSERVED columns | deterministic rules are explicit and auditable |
| BLOCKER pills, exceptions-first sort | exceptions are the workflow, not an afterthought |
| Source evidence drawer (document, page, section, highlighted span) | every extracted field is citation-grounded |
| RFIs with missing fields | abstention over hallucination |
| Routing pill (tier, model, token estimate) | context-aware model routing at the 100K boundary |
| Audit trail | every state change is attributable and timestamped |
| AUTO_REJECTED read-only case | hard filters spare human and LLM cycles |

## API-only demo

The same flow without a browser:

```bash
# registered workflows and their case counts
curl -s http://127.0.0.1:8080/api/workflows

# the review queue
curl -s http://127.0.0.1:8080/api/cases

# one case: record, normalized run and available actions
curl -s http://127.0.0.1:8080/api/cases/fac-003

# apply a human resolution; the workflow re-runs
curl -s -X POST http://127.0.0.1:8080/api/cases/fac-003/actions \
  -H 'Content-Type: application/json' \
  -d '{"action": "RESOLVE", "field": "confidence", "value": "0.95"}'

# verify a citation in the evidence drawer; re-runs the deterministic rules
curl -s -X POST http://127.0.0.1:8080/api/cases/fac-001/actions \
  -H 'Content-Type: application/json' \
  -d '{"action": "VERIFY", "values": {"certified_panel_amps": "250"}, "page_number": 7}'

# record a decision
curl -s -X POST http://127.0.0.1:8080/api/cases/site-001/actions \
  -H 'Content-Type: application/json' \
  -d '{"action": "APPROVE", "note": "Shortlist accepted"}'
```

## Troubleshooting

- `ModuleNotFoundError` for a workflow package: the `PYTHONPATH` is missing one
  of the five `src` directories - use the full command above.
- `Address already in use`: pass another `--port`.
- Resolved cases persist until the server restarts (in-memory store).
