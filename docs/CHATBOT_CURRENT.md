# Current chatbot flow

## Entry points and state

Twilio posts WhatsApp messages to `/whatsapp` in `backend/main.py`. The webhook validates Twilio's signature in production, retrieves supported images, PDFs, or voice notes, and calls `bot.handle(sender, text, msg_id, media)`. Voice input is downloaded with Twilio authentication, converted to 16 kHz mono WAV with ffmpeg, and sent through `backend/language_service.py` (Bhashini ULCA first, optional Groq ASR fallback). Requested task/language pairs are checked against the live ULCA pipeline config; unavailable voice tasks fall back to an explicit text prompt. Temporary local audio files are removed, and the Twilio media resource is deleted after handling. Only the transcript—not the audio URL or recording—is retained with a confirmed order. The language registry, provider language IDs, onboarding prompts, and TTS number words are in `backend/language_config.json`. `backend/llm.py` extracts photo text and order details. Unsupported media and unreadable content receive explicit replies. `bot.py` normalizes the sender, looks up an active database user (the database supplies the role), handles language and owner-role commands, and offers the message to `convo.handle` before its older command handlers. `MessageSid` deduplication is currently held in the process-local `bot.SEEN` set.

`convo.py` persists guided-flow steps in `db.ChatState` (SQLite/Postgres JSON data and timestamp). Its configured TTL discards stale state. In addition to the order and member steps, buyer-specific states handle quote details and confirmation, reorder selection/confirmation, cancel/change request selection and confirmation, and reminder preference confirmation. The bot retains text/numbered command fallbacks for existing flows.

## Role flows and service calls

- **Buyer:** order creation still requires confirmation before calling `svc.submit_order`. New quote, status, reorder, change/cancel request, and reminder preference flows call buyer-specific `svc` methods. Buyer order/status/reorder reads are filtered by `buyer_id`; cancel/change messages are persisted and sent to the group leader, never applied automatically. Existing `ACCEPT` and delivery sign-off commands retain their prior behavior.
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

Voice transcripts are echoed back for confirmation before command handling; order details continue through the existing full order-summary confirmation. Standard voice replies retain the text response and may include short audio. TTS amounts and common abbreviations are expanded before synthesis. Generated audio is cached by normalized text/language, exposed only by short-lived signed URLs, and purged after the configured cache TTL. Locally, ffmpeg must be installed and on `PATH`; the Docker image installs it. `svc._tell` and several reminder paths still send text messages; other reminder messages use the recipient's stored language. Consent is recorded at registration and remains explicit in the guided WhatsApp flow.

### Voice-first replies

`User.voice_first` defaults to off. A group leader can enable or disable it when adding a member or editing that member in the Team view; the API restricts edits to active members of the leader's own group. A voice note also opts that reply into voice-first mode without changing the saved preference. In voice-first mode the webhook sends a media-only WhatsApp reply; it does not include a text body. If TTS or the synchronous Twilio media-send request fails, the webhook sends the text fallback and logs only the failure category/status, not message content or phone numbers. When TTS cannot produce audio for the selected language, the member receives the fallback and her group's leader is notified.

For a first-contact voice registration, the language prompt is synthesized with all five language options. While that choice is pending, ASR checks the supported language pipelines and accepts a spoken language name. Registration prompts and numbered choices are phrased for speech. Spoken yes/no/change-language intents are localized for English, Hindi, Marathi, Bengali, and Tamil; unclear confirm-before-write answers trigger one more spoken prompt and then a group-scoped leader handoff. No unclear answer confirms a write. “Again” replays the last voice reply once; the replay text expires after five minutes. Replies are shortened to about 250 characters before synthesis, and currency amounts use the existing spoken-number normalization.

Incoming voice recordings are deleted from Twilio after processing; downloaded and converted audio exists only in short-lived temporary files. Generated TTS/pay-slip audio files are cached for at most five minutes and a cleanup task purges expired files. No raw incoming audio is stored in application state.

### Manual voice-first test checklist

- Add a member without the preference and verify voice-first is off. Add another with it on, then toggle it off and on from the Team view. Verify a non-leader cannot change the setting and a leader cannot change a different group's member.
- With voice-first enabled, send a voice note and verify the reply contains audio only. Repeat with voice-first disabled and verify a voice note still gets an audio-only reply for that turn, while a later text message returns to text.
- Mock TTS failure and Twilio media-send failure separately. Verify each returns text, logs the failure without a phone number or message text, and does not claim that audio was sent. Mock unavailable TTS for a language and verify a group-scoped leader alert.
- Start registration with a voice note, listen to the five language options, then choose a language by speaking its name. Complete registration with spoken role, consent, and skill choices; also verify the leader can select a member's language when adding them.
- In each supported language, say yes and no at confirm-before-write prompts and verify only yes commits. Give an unclear answer twice; verify there is one spoken retry, then leader escalation, and no write. Test “again” and verify the last reply is repeated no more than once.
- Say “change language” in each supported language, select another language by voice, and verify subsequent audio uses that language. Exercise numbered menus using spoken option names or number words rather than typed commands.
- Send a voice note with low ASR confidence and verify the Twilio recording is deleted. Verify raw audio is absent from application state and cached pay-slip/TTS audio disappears after its short TTL.

## Pay explanation (Phase 2)

A registered member can ask “Why was I paid this?” in English, Hindi/Hinglish, Marathi, Bengali, or Tamil by text or voice. The bot defaults to her latest payout period, aggregates all her payout lines for that month (India Standard Time), and lists up to three other recent periods/orders. A member can request a specific `YYYY-MM` period or `ORDER <number>`. If no payout line exists, the bot says so instead of presenting invented zero earnings.

`svc.member_pay_explanation` enforces member-self access and limits leader lookups to members in the leader's group. Buyers and other roles are denied. Pay is calculated in Python from the member's payout lines (`accepted pieces × recorded rate`); pending rework, quality reasons, recorded advances/deductions, net total, payout status, and recorded approvers are rendered with the five-language catalog. Translators are used only for free-text reasons. A translated reason is accepted only if every digit sequence is preserved; otherwise the original reason is shown. Leaders can record reasoned advances/deductions through `POST /api/leader/members/{member_id}/pay-adjustments`; the append-only ledger records the actor and adjustment details. Order-level adjustments are attached to one order; month-level adjustments are counted once in a period view.

Each explanation offers a private concern flow and a replay. Voice-first members hear these as spoken options; the second option reuses the selected period/order, with a short voice summary when TTS is available for that language. Pay-explainer audio uses the existing short-lived voice cache and is purged by the cache cleanup loop. Voice-provider gaps degrade to text, as in Phase 1.

## Buyer WhatsApp bot (Phase 4)

Registered buyers are identified by their active phone-number account and `buyer` role. Buyer intents are configured in `backend/language_config.json` for English, Hindi/Hinglish, Marathi, Bengali, and Tamil; the language/voice layer remains responsible for ASR/TTS availability. Voice transcripts go through the existing echo-and-confirm step. If voice is unavailable, the webhook continues with text.

- **Instant quote:** the buyer supplies product, quantity, and deadline. Missing fields are asked in the buyer's language. After the buyer confirms the request, `svc.buyer_quote` uses the group's active rate card and deterministic price/feasibility checks. Only a safe estimate is returned; the reply explicitly says the group confirms before an order is placed. Below-floor, infeasible, and un-evaluable requests create a leader-review item and tell the buyer the group will confirm shortly. The buyer never sees costs, floors, margins, wages, or member data. No order is placed by requesting a quote.
- **Status/reorder:** status and reorder queries use buyer-scoped order retrieval. Reorder displays the saved product, quantity, price, deadline, and specifications; the buyer must confirm before a new order is submitted. Localized digits are normalized for order IDs and numbered confirmations.
- **Cancel/change:** these create pending `BuyerRequest` records only after the buyer reviews and confirms the request. They notify active leaders in the order's group. The order itself remains unchanged. Leaders can use `BUYERREQUESTS` on WhatsApp to view their group's pending queue; it does not expose buyer phone numbers or internal pricing.
- **Delivery reminders:** `svc.run_reminders` uses the existing scheduler (or `/api/cron/reminders` when configured externally). Reminder claims have a unique `(order_id, reminder_key)` constraint so repeated scheduler runs do not send duplicates. Buyers can send `STOP REMINDERS` or `START REMINDERS`; both preference changes require confirmation. Reminders use only approved Twilio Content templates, never free-form messages. Delivery failures are logged without phone numbers; an attempted reminder is not retried, to preserve at-most-once delivery.
- **Localization/numbers:** buyer-facing message templates and statuses are in `language_config.json`. Numeric fields are checked after rendering; if a translated/localized template drops a numeric sequence, the bot uses a plain fallback that retains the original numbers. Pricing and order totals remain deterministic in Python.

### Twilio reminder templates to submit for approval

Create one WhatsApp Content template per locale (`en`, `hi`, `mr`, `bn`, `ta`) using the corresponding localized body below. Map template variables consistently: `{{1}}` order number, `{{2}}` product, `{{3}}` localized status, `{{4}}` delivered count, `{{5}}` ordered count. Set the matching SID in `.env` as `TWILIO_BUYER_REMINDER_CONTENT_SID_<LOCALE>`. The scheduler sends no reminder if the SID is missing or Twilio rejects the request.

- **English:** `Delivery update for order #{{1}} ({{2}}): {{3}}. Delivered {{4}} of {{5}}. Reply STATUS for details or STOP REMINDERS to opt out.`
- **Hindi:** `ऑर्डर #{{1}} ({{2}}) की डिलीवरी जानकारी: {{3}}। {{5}} में से {{4}} पहुँचे। जानकारी के लिए STATUS या रिमाइंडर बंद करने के लिए STOP REMINDERS लिखें।`
- **Marathi:** `ऑर्डर #{{1}} ({{2}}) ची डिलिव्हरी माहिती: {{3}}. {{5}} पैकी {{4}} मिळाले. तपशीलासाठी STATUS किंवा स्मरणपत्रे बंद करण्यासाठी STOP REMINDERS लिहा.`
- **Bengali:** `অর্ডার #{{1}} ({{2}}) ডেলিভারি আপডেট: {{3}}। {{5}}-এর মধ্যে {{4}}টি পৌঁছেছে। বিস্তারিত জানতে STATUS বা রিমাইন্ডার বন্ধ করতে STOP REMINDERS লিখুন।`
- **Tamil:** `ஆர்டர் #{{1}} ({{2}}) டெலிவரி தகவல்: {{3}}. {{5}}-இல் {{4}} வந்தன. விவரத்திற்கு STATUS அல்லது நினைவூட்டலை நிறுத்த STOP REMINDERS எனப் பதிலளிக்கவும்.`

### Manual buyer-bot test checklist

- From a registered buyer phone, request a quote in each supported language, including one voice note where ASR is configured. Check transcript confirmation, localized prompts, number preservation, and that no order exists after the quote response.
- Exercise a safe quote, a below-floor quote, an infeasible deadline, and a pricing-evaluation failure. Confirm only the safe estimate is shown to the buyer; all other cases create a leader review request and never reveal internal pricing.
- Ask for status for an owned order and for another buyer's order ID. Confirm the latter returns no details. Try buyer commands from a member and a leader and confirm they cannot access buyer order data.
- Reorder an existing order. Verify all saved details are shown, nothing is created before confirmation, and confirming creates a new order with the same details.
- Submit cancel and change requests. Verify a second confirmation is required, the leader gets a WhatsApp alert and sees the request via `BUYERREQUESTS`, and the order is not modified automatically.
- Run the reminder scheduler twice for a due delivery. Confirm one approved Content template is sent with the correct localized variables. Opt out and rerun; confirm no further reminder is sent. Repeat with a missing SID and verify no free-form reminder is sent.
- Test Bengali/Tamil local digits for order selection and confirmation, plus the number-preservation fallback by mocking a broken translation.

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

`db.py` defines users, groups, orders, ledger events, OTPs, guided state, rate cards, member pay adjustments, buyer requests, and buyer reminder claims. Startup `bootstrap.ensure()` creates tables and idempotently adds user preference columns for SQLite and PostgreSQL; no separate migration runner is present. `svc.py` enforces authorization and uses the append-only ledger; buyers receive a restricted order view. `backend/test_app.py`, `backend/test_buyer_bot.py`, `backend/test_engine.py`, `backend/test_pay_explainer.py`, and `backend/conftest.py` provide the test suite and a test-only seeded world. Provider calls are replaced with fakes in focused tests. The webhook signature is mandatory when a Twilio token is configured outside development.

Current reliability gaps: weak rule-based multilingual order parsing, no complete five-language legacy message catalog, process-local webhook idempotency, live ASR/TTS availability depends on each language's configured provider pipeline, reminder delivery is at-most-once (failed sends are not retried), and effective hourly price estimates are not individualized by stage/member.
