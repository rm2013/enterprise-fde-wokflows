# Global Engineering Standards for Hybrid Agentic Workflows

1. **Deterministic Core + Agentic Edge:**
   - Never use an LLM for arithmetic, unit conversions, financial reconciliation, or RBAC filtering.
   - Implement all math, currency checks (`decimal.Decimal`), and rule gates in pure Python (`pydantic>=2.0`) or SQL (`duckdb`).

2. **Abstention Over Hallucination:**
   - Missing upstream metadata (`None` / `NULL`) must never be guessed or inferred.
   - Emit explicit `MISSING_DATA` flags and generate structured Requests for Information (RFIs).

3. **Citation Grounding:**
   - Every LLM-extracted field must include `source_doc_id`, `page_number`, and a verbatim `evidence_span`.

4. **Context-Aware Model Routing:**
   - Route single-document extractions (<100K tokens) to `STANDARD_MODEL` via the OpenAI-compatible client.
   - Route multi-document cross-reference audits (500K–4M tokens) to `LONG_CONTEXT_MODEL` (e.g., SubQ Savant or equivalent 4M-token endpoint) via configurable environment variables.

5. **Test-First Guardrails:**
   - Every deterministic rule must have corresponding `pytest` assertions verifying boundary conditions, `NULL` inputs, and failure routing.
   - Keep zero company-specific branding or hardcoded credentials in code or fixtures.

## OpenCode Execution & Verification Loop
- Always run commands inside the local virtual environment (`.venv/bin/pytest`, `.venv/bin/ruff`, `.venv/bin/mypy`).
- After creating or modifying any module, run `.venv/bin/pytest` and `.venv/bin/ruff check .` immediately. Do not finish a task until all tests and lint checks pass with zero errors.
- Use `src`-layout imports matching `pyproject.toml` (`from lease_readiness...`, `from draw_auditor...`, `from site_triage...`, `from shared.model_router...`).
