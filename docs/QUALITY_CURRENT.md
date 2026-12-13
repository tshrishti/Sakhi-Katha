# Current Photo Quality System

## What exists today

- `backend/screening.py` builds a buyer-specification checklist and calls a Groq vision model when `GROQ_API_KEY` is set.
- `backend/svc.py` stores sample submissions in the order JSON under `quality`, runs screening after submission, and keeps the leader's Pass/Rework decision separate from AI advice.
- `backend/media.py` downloads Twilio WhatsApp media from approved Twilio hosts and converts images to 640 px and 1280 px JPEG data URLs.
- `backend/main.py` receives `NumMedia`, `MediaUrl0`, and `MediaContentType0` from Twilio; image messages are handled by the WhatsApp bot and dashboard APIs.
- `backend/bot.py` and `backend/convo.py` provide the member sample flow and leader review commands.
- `backend/db.py` writes every state change to the hash-chained ledger and `backend/events.py` projects role-safe live updates to `/api/stream`.
- `backend/notify.py` sends WhatsApp notifications.
- The leader dashboard has a Quality tab and the member dashboard has task/history surfaces. Existing sample photos are visible only through the authenticated leader photo route.
- Existing tests cover screening, fake vision responses, ledger events, role scope, and leader decisions.

## Where photos are stored now

Photos remain in the order JSON as private data URLs in the MVP. Phase 1 now also creates a `quality_images` row and stores resized, EXIF-stripped, face-blurred bytes in a local `quality-storage` directory (or falls back to the configured data-URL evidence field). `STORAGE_URL` is configured but an S3-compatible driver is not yet implemented.

The sample image route remains authenticated and leader-only:

- `GET /api/leader/orders/{oid}/quality/{i}/photo`

Buyer and officer views do not receive photo or screening data. Officer ledger updates are aggregate-only.

## How the existing checklist works

`backend/quality/spec.py` drafts a checklist from the structured order's product, size, colour, specifications and packaging, then merges generic stitching, finish, stain and colour checks. The buyer form's `specifications` field is included (as well as the older `specs` key). Leaders can edit it with the existing checklist API and dashboard control. It is kept in the order JSON and recorded in `quality_specs`; saving edits marks the spec leader-approved and increments its version.

The buyer order form accepts an optional reference photo. It is re-encoded by the existing intake, stored outside public static files, and linked from the order's `quality_specs`. Only the order's group leader can fetch it through the authenticated reference-photo route; buyer views and officer views do not receive it.

In the leader's Quality tab, each checklist item can be confirmed as OK or marked as a defect before Pass/Rework. Every decision persists one `quality_labels` row per checklist item, including the AI status/confidence where available. An overall decision remains human-owned and is recorded separately. Leaders can also ask for a new sample photo; this marks that attempt as a retake and notifies the member without deciding the piece or changing pay.

The tab's v1 insights report first-pass rate, AI/leader agreement, retake rate and the most common leader-marked checklist items. Percentages are suppressed until the corresponding metric has at least 20 samples, and every displayed metric reports its sample size.

## What the AI is asked today

The existing Groq vision prompt asks for JSON with one result per checklist item: `met`, `possible_defect`, or `cannot_tell`, with a confidence from 0 to 1 and an evidence sentence. Member notes and text in photos are explicitly called untrusted. The model is advisory only; it cannot decide Pass/Rework or alter pay.

The Phase 1 pipeline additionally:

- re-encodes uploads as JPEG, removes EXIF metadata and resizes to at most 1280 px;
- detects and locally blurs available face regions;
- runs cheap Photo-QA checks for resolution, darkness, brightness and blur;
- exposes a provider/fake contract and deterministic Judge/Coach modules under `backend/quality/`;
- returns `retake`, `needs_attention`, `looks_ok`, or `unsure` recommendations without changing leader decisions;
- records additive quality tables for images, specs, samples, labels and model versions;
- sends an immediate WhatsApp photo acknowledgement and processes downloaded photos in a FastAPI background task.

Phase 2 adds the order-driven SPEC checklist, private buyer reference-photo storage and review display, item-level leader labels, leader-requested retakes, and suppressed-until-20 v1 metrics.

## Missing compared with the full quality specification

- Measuring-card ArUco measurement, CIELAB colour comparison and silhouette/shape agents.
- Reference-photo comparison (the image is displayed next to the sample, but no visual comparison agent exists yet).
- A second consistency pass beyond the optional budgeted zoom crops; the current model output validation remains the existing screening schema.
- A production S3-compatible storage implementation and database-byte fallback.
- Retention deletion, delete-my-photos requests and group learning consent management.
- A complete learning calibration and approved threshold pipeline; v1 metrics are descriptive only.
- Quality certificates and supplier quality profiles.
- Real-photo evaluation results. The new evaluation harness is supplied with synthetic predictions only and is not evidence of real-world accuracy.

These are intentionally left for later phases. Phase 1 uses only local checks and a fail-soft Groq defect check.

## Phase 4 learning and business records

- `backend/quality/learning.py` computes dependency-light label metrics, monotonic per-item calibration, threshold proposals, active-learning queue scores and shadow/A-B metadata.
- Threshold proposals remain inactive until the leader approves them; approval creates a versioned `quality_models` row and supersedes the previous active row.
- Shadow candidates are stored separately and marked as not affecting users.
- Leader APIs expose learning status, threshold approval, supplier profile and rework-avoided estimates. The dashboard shows sample sizes and suppresses percentages until enough recorded decisions exist.
- Quality certificates are generated only from recorded order/sample data as a group-recorded quality check; PDF and QR web endpoints carry caveats and never claim authority certification.
- Member dashboards show only their own coaching tip and private trend. Officer summaries contain only aggregates and `<3` small-group suppression.

## Phase 5 agentic depth and evaluation

- `screening.screen` offers an opt-in crop zoom loop (`QUALITY_AGENTIC_ZOOM=1` or `zoom_enabled=True`). It is disabled by default, hard-capped at three total model invocations/two crops/20 seconds/USD 0.03 estimated cost per sample, and retains the initial answer or downgrades disagreement to `cannot_tell`.
- `backend/tools/export_quality_dataset.py` requires an operator environment gate, an explicit consent confirmation, per-image consent, a face-blurred flag and an EXIF-free JPEG. It omits person/order/sample IDs and free-text fields. There is no separate auditable group export-consent record yet; see `docs/QUALITY_NEW.md`.
- `backend/tools/eval_quality.py` reports per-agent/item metrics, leave-one-agent-out ablations, held-out calibration effects, and latency/estimated-cost fields. Its generated 75-record starter is synthetic and has no photographs; no real-photo quality numbers are currently available.
- See `docs/QUALITY_EVAL.md` for evaluation input and limitations, and `docs/QUALITY_NEW.md` for extension and privacy procedures.
