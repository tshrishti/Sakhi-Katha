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

The checklist is built from the order product, size, colour, free-text specifications and packaging, then merged with generic stitching, finish, stain and colour checks. Leaders can edit it with the existing checklist API and dashboard control. It is kept in the order JSON and now also recorded in `quality_specs`.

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

## Missing compared with the full quality specification

- Measuring-card ArUco measurement, CIELAB colour comparison and silhouette/shape agents.
- Buyer reference photos and leader-editable item-level visual review.
- Consistency repeats/crops, zoom loop and full defect-agent schema validation.
- A production S3-compatible storage implementation and database-byte fallback.
- Retention deletion, delete-my-photos requests and group learning consent management.
- A complete learning calibration and approved threshold pipeline.
- Quality certificates and supplier quality profiles.
- The full evaluation harness and real-photo metrics.

These are intentionally left for later phases. Phase 1 uses only local checks and a fail-soft Groq defect check.
