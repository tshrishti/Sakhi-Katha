# Extending the quality-check system

## Architecture

The quality pipeline lives in `backend\quality\`: image intake and photo QA run locally, specialized agents return item-level evidence, and `judge.py` deterministically combines those results. `screening.py` adapts the existing Groq vision service to the checklist and keeps the model advisory. The service layer stores AI evidence separately from leader Pass/Rework decisions. AI output does not reject a piece, change pay, or assign work.

The optional DEFECT-agent zoom loop is in `quality\agents\zoom.py` and is integrated into `screening.screen`. It is off unless explicitly enabled. The first vision response may request normalized crop boxes for known checklist IDs. The server validates bounds, creates crops from the already prepared image, and asks the same vision provider to inspect them. It makes no more than three vision invocations total or two crop invocations; time and estimated-cost budgets are also enforced. Invalid requests, timeouts, cost exhaustion, provider failure, or disagreement preserve the initial validated answer or downgrade the disputed item to `cannot_tell`. A crop never makes the human decision.

The offline reporter, `tools\eval_quality.py`, consumes item-level predictions and human labels without calling a model. `tools\export_quality_dataset.py` is a separate, opt-in utility for consented anonymized JPEG/label pairs; exports are not created by the web request path.

## Adding an agent

1. Add a module under `backend\quality\agents\` and return the shared `ItemResult` shape (`item`, `status`, `confidence`, `note`, `region`, `source`, `measured`).
2. Keep the agent deterministic where possible, bounded in time, and fail-soft (`unsure` rather than raising). It must not write to the database, send messages, or decide Pass/Rework.
3. Add focused unit tests for normal evidence, missing/unclear evidence, and exceptions/timeouts. Use synthetic fixtures; do not commit member photos.
4. Wire the agent into the relevant orchestrator/service flow and keep it optional if it requires a remote dependency. Preserve the existing screening and service APIs.
5. Add the source and item to a consented, independently labeled evaluation set. Run the evaluation harness and document sample counts, latency/cost, ablations, and synthetic-vs-real limitations before discussing performance.

## Adding a defect/checklist type

Checklist IDs are short stable identifiers such as `c1`; display text comes from the order checklist. Add a defect type by extending the checklist/spec mapping and any curated coach text, then test that malformed or absent evidence remains `unsure`. Avoid putting member names, phone numbers, order details, or free-text notes in machine-learning labels. Labels describe the checklist result, not a member's quality or worth.

## Running evaluations

See [QUALITY_EVAL.md](QUALITY_EVAL.md) for the input schema, generated starter, metrics and commands. The harness is offline and reports metrics on supplied labels only. The generated synthetic starter validates tool behavior but is not a model benchmark. Keep evaluation and output files out of public/static paths and version control unless explicitly reviewed.

## Privacy and consent settings

- Agentic zoom is disabled by default. Configure `QUALITY_AGENTIC_ZOOM=1` only after review; reduce `QUALITY_ZOOM_MAX_CALLS`, `QUALITY_ZOOM_MAX_CROPS`, `QUALITY_ZOOM_MAX_SECONDS`, and `QUALITY_ZOOM_COST_BUDGET_USD` to stricter values as needed. Total invocations also respect the lower `QUALITY_VLM_CALLS_MAX`, and each provider request respects `QUALITY_VLM_TIMEOUT_S`. The fixed estimated per-call cost is configured with `QUALITY_VLM_ESTIMATED_COST_PER_CALL_USD`; it is not an invoice amount.
- Dataset export additionally requires both `QUALITY_DATASET_EXPORT_ENABLED=1` and the explicit `--confirm-consent` CLI flag. Run only after obtaining applicable member and group consent and checking that the current `quality_images.consent_ok` flag represents that permission. The exporter only includes rows where consent is true, the image was face-blurred, the JPEG is readable and has no EXIF, and checklist labels are coded IDs. It omits sample/member/order IDs, names, phone numbers, notes, and free-text reasons.
- Export to a new access-restricted directory, not a website/static directory. Do not send exports to a third party or commit them. Delete the export when the approved research purpose ends. Protect export storage and backups with access controls and encryption.
- `consent_ok` is the available per-image gate; the schema does not record a separate, auditable group-level export-consent record or consent expiry. Operators must verify group permission outside this tool until that data model exists. No opted-in dataset means no export.
- Keep `GROQ_API_KEY` and model credentials in deployment secrets. Face blurring and EXIF stripping are upstream requirements; if either cannot be verified, do not export.

Example from `backend\` after consent and access controls have been checked:

```powershell
$env:QUALITY_DATASET_EXPORT_ENABLED = "1"
python tools\export_quality_dataset.py --output .\private-quality-export --confirm-consent
```

The export is a new local copy of sensitive data even when anonymized. Check storage permissions, backups, retention, and deletion before use.
