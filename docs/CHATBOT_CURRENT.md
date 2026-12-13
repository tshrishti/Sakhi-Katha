# Current chatbot flow

## Entry points and state

Twilio posts WhatsApp messages to `/whatsapp` in `backend/main.py`. The webhook validates Twilio's signature in production, retrieves supported images, PDFs, or voice notes, and calls `bot.handle(sender, text, msg_id, media)`. Voice input is downloaded with Twilio authentication, converted to 16 kHz mono WAV with ffmpeg, and sent through `backend/language_service.py` (Bhashini ULCA first, optional Groq ASR fallback). Requested task/language pairs are checked against the live ULCA pipeline config; unavailable voice tasks fall back to an explicit text prompt. Temporary local audio files are removed, and the Twilio media resource is deleted after handling. Only the transcript—not the audio URL or recording—is retained with a confirmed order. The language registry, provider language IDs, onboarding prompts, and TTS number words are in `backend/language_config.json`. `backend/llm.py` extracts photo text and order details. Unsupported media and unreadable content receive explicit replies. `bot.py` normalizes the sender, looks up an active database user (the database supplies the role), handles language and owner-role commands, and offers the message to `convo.handle` before its older command handlers. `MessageSid` deduplication is currently held in the process-local `bot.SEEN` set.

`convo.py` persists guided-flow steps in `db.Convo` (SQLite/Postgres JSON data and timestamp). Its two-hour in-memory-configured TTL discards stale state. The step handlers are `menu`, `buyer_name`, `details`, `missing`, `confirm`, `edit`, `after_submit`, `quote_price`, `check_pick`, `review_pick`, `review_act`, `resolve_note`, `work_menu`, `work_order`, `work_pieces`, `work_sample`, `work_issue`, `earn_act`, and `earn_reason`. Free-text and numbered-choice classifications are in `FREE` and `ESCAPE`. `STOP` currently clears the whole flow; typed role commands are allowed as a fallback in selected steps.

## Role flows and service calls

- **Buyer:** the guided flow gathers a buyer/business name, parses an order, asks for missing fields, and requires confirmation before calling `svc.submit_order`. It currently chooses `svc.groups()[0]`. The check flow uses `svc.my_orders`; direct commands also call `svc.accept_quote`, `svc.signoff`, and `svc.cancel`.
- **Leader:** order review calls `svc.my_orders` and `svc.review`; actions call `svc.quote`, `svc.accept_quote`, `svc.plan`, `svc.start`, `svc.risk`, `svc.propose_payout`, `svc.approve_payout`, and `svc.resolve_dispute`. Checklist, quality, delivery, blocking, and cancellation commands use the corresponding `svc` functions.
- **Member/seller:** tasks and earnings use `svc.tasks` and `svc.earnings`; task actions call `svc.accept_task`, `svc.decline`, `svc.report_done`, `svc.submit_sample`, and `svc.report_issue`; pay approval and disputes use `svc.approve_payout` and `svc.dispute`. `svc.py` owns role/group/order authorization, business rules, ledger writes, and notifications for both the bot and REST dashboards.
- Self-registration in `bot._onboard` is process-local and currently asks for language, name, role, and (for members) skill. `svc.register_self` creates the user immediately and assigns a member to the first group; there is no group-code or leader-approval step.

The conversational order path accumulates text/transcripts/OCR, invokes `llm.extract_details`, and asks for product, quantity, offered price, and delivery days. `llm.py` uses Groq when configured and falls back to `engine.parse_order`; `defaults.py` and `ratecards.py` define known products and their pricing templates. The current guided product-missing step accepts arbitrary text. Existing buyers are asked for a buyer name again.

## Price guardrails (Phase 3)

When a buyer submits an offer below the group's floor, active group leaders
receive a WhatsApp warning with the per-piece cost breakdown, shortfall, and
estimated average effective hourly earning. A leader creating an order on
WhatsApp sees the deterministic price and feasibility check before choosing an
action. The hourly figure is an average based on the product's configured
total labor minutes; the current model has no stage-specific time estimates.

A leader can quote below floor only with a reason. The guided WhatsApp quote
flow asks for the reason; the direct command form is
`QUOTE <order> <price> REASON <reason>`. Without a reason, no quote is sent.
The leader alert and Pricing-tab view remain available for review, and a
reasoned override is recorded in the existing append-only ledger. Buyers do
not receive the internal cost breakdown and are not automatically rejected.

## Localization and outbound messages

New users are offered English, Hindi, Marathi, Bengali, and Tamil; Hinglish input is treated as Hindi. The language list and provider codes are read from `backend/language_config.json`. `db.User.preferred_language` is added/backfilled from the existing `lang` column, and language changes keep both fields synchronized for compatibility. Legacy status, task, and reminder templates still live in `i18n.py`; Marathi, Bengali, and Tamil coverage for those legacy flows is not complete in this phase.

Voice transcripts are echoed back for confirmation before command handling; order details continue through the existing full order-summary confirmation. The webhook returns text for every reply and, when Bhashini TTS is available, also attaches short audio for voice replies and member pay-slip requests. TTS amounts and common abbreviations are expanded before synthesis. Generated audio is cached by normalized text/language, exposed only by short-lived signed URLs, and purged after the configured cache TTL. Locally, ffmpeg must be installed and on `PATH`; the Docker image installs it. `svc._tell` and several reminder paths still send text messages; other reminder messages use the recipient's stored language. Consent is currently recorded by `svc.consent` or at member registration, but WhatsApp registration treats continuing as consent rather than asking explicitly.

## Pay explanation (Phase 2)

A registered member can ask “Why was I paid this?” in English, Hindi/Hinglish, Marathi, Bengali, or Tamil by text or voice. The bot defaults to her latest payout period, aggregates all her payout lines for that month (India Standard Time), and lists up to three other recent periods/orders. A member can request a specific `YYYY-MM` period or `ORDER <number>`. If no payout line exists, the bot says so instead of presenting invented zero earnings.

`svc.member_pay_explanation` enforces member-self access and limits leader lookups to members in the leader's group. Buyers and other roles are denied. Pay is calculated in Python from the member's payout lines (`accepted pieces × recorded rate`); pending rework, quality reasons, recorded advances/deductions, net total, payout status, and recorded approvers are rendered with the five-language catalog. Translators are used only for free-text reasons. A translated reason is accepted only if every digit sequence is preserved; otherwise the original reason is shown. Leaders can record reasoned advances/deductions through `POST /api/leader/members/{member_id}/pay-adjustments`; the append-only ledger records the actor and adjustment details. Order-level adjustments are attached to one order; month-level adjustments are counted once in a period view.

Each explanation ends with `1` to raise a private concern or `2` to hear it again. The first option connects to the existing private member concern flow; the second reuses the selected period/order and sends the text again, with a short voice summary when TTS is available for that language. Pay-explainer audio uses the existing short-lived voice cache and is purged by the cache cleanup loop. Voice-provider gaps degrade to text, as in Phase 1.

### Manual test checklist

- Ask the question by text in each of the five languages; check that each reply is localized, includes the member's own line-item math, approval state, and the two options.
- Ask by voice where the configured ASR supports the language. Confirm that a text reply is always returned; where TTS is configured, confirm a short spoken summary is attached.
- Test a period containing multiple orders, then request one listed `YYYY-MM` period and one `ORDER <number>`. Confirm month-level deductions appear once and order-level deductions appear only for their order.
- Try a member with no payout, zero accepted pieces, all pieces in rework, a pending approval, and deductions greater than accepted earnings. Confirm no exception and no clamping of a negative net amount.
- As a member, select `1`, submit a concern, and confirm the private concern flow acknowledges it; select `2` and confirm the same explanation is replayed.
- As a leader, view a member in the same group and record an advance/deduction with a reason; verify the explanation and audit ledger. Confirm another group's member returns not found.
- Confirm a buyer cannot access either member pay endpoint and one member cannot retrieve another member's breakdown.
- Mock translation to remove or alter a number and verify that the original free-text reason is used. Wait past the configured audio TTL and verify the cached pay audio is no longer available.

## Persistence, safety, and tests

`db.py` defines users, groups, orders, ledger events, OTPs, guided `convos`, rate cards, and the member pay-adjustment table. Startup `bootstrap.ensure()` creates tables, including the new adjustment table, for SQLite and PostgreSQL; no separate migration runner is present. `svc.py` enforces authorization and uses the append-only ledger; buyers receive a restricted order view. `backend/test_app.py`, `backend/test_engine.py`, `backend/test_pay_explainer.py`, and `backend/conftest.py` provide the test suite and a test-only seeded world. Provider calls are replaced with fakes in focused tests. The webhook signature is mandatory when a Twilio token is configured outside development.

Current reliability gaps relevant to later phases: weak rule-based multilingual order parsing, no complete five-language legacy message catalog, process-local webhook idempotency, live ASR/TTS availability depends on each language's configured provider pipeline, and effective hourly price estimates are not individualized by stage/member. Buyer-side enhancements are not part of Phase 3.
