# Sakhi Khata

Sakhi Khata is a WhatsApp-first commerce and financial operations platform for women-led Self-Help Groups (SHGs). It connects buyers, group leaders and members in one transparent workflow for product discovery, quotations, counter-offers, order planning, production, quality review, delivery, demo payments and fair payouts.

The backend, dashboards and WhatsApp bot use the same database and business-rule layer. It is designed for live SHG operations and for realistic demonstrations on desktop and mobile.

## What the application includes

### Buyer experience

- Phone-number plus WhatsApp OTP login
- Buyer dashboard with Home, Orders, Catalogue, New Order, Group and Me tabs
- Structured catalogue with product photographs, descriptions and prices
- Amazon/Flipkart-style product browsing
- Cart-based checkout
- Custom product orders outside the catalogue
- Quantity, delivery deadline, colour, address and specification details
- Reference-photo upload
- Buyer counter-offer negotiation
- 25% advance, 25% production and 50% delivery demo payments
- Delivery sign-off and shortfall handling
- Order ratings
- SHG Digital Passport and supplier trust information
- Live order and activity updates

### Group-leader experience

- Leader dashboard with Overview, Orders, Team, Quality, Delivery, Payouts, Buyers, Pricing, Catalogue, Forecast, Passport and Alerts tabs
- Order feasibility and fair-price review
- Quote and counter-offer management
- Automatic fair-work planning
- Member and skill-based task allocation
- Quality sample review
- Ready-for-dispatch and dispatch management
- Payment milestone and stock-reserve visibility
- Automatic member payout release records
- Buyer contact access logging
- Private order notes
- Leave, notice and member issue management
- Editable catalogue products
- 30-day demand forecast
- Digital Passport score and recorded performance

### Member experience

- Member dashboard with Home, My Tasks, Earnings, Notices and Me
- Assigned-work, progress and capacity views
- Task acceptance and decline
- Work reporting
- Quality sample submission
- Pay-slip and payout-release visibility
- Leave requests
- Private concern reporting

### Mission-officer experience

- Group-level aggregate reporting
- Private member-concern inbox
- CSV export
- Ledger verification
- Group-level privacy protections

### Mission-officer sign-in

The Mission Officer portal uses its own username/password form instead of WhatsApp OTP:

- Username: `admin`
- Password: `sakhi@123`

Configure `OFFICER_USERNAME` and `OFFICER_PASSWORD` in the deployment environment. Other roles continue to use registered-phone WhatsApp OTP login.

## SHG Digital Passport

The Digital Passport provides a transparent trust view based on recorded application data:

- Active member count
- Declared daily production capacity
- Recorded member skills
- Closed and delivered order count
- On-time delivery percentage
- Quality pass percentage
- Buyer ratings
- Open disputes

Passport score components:

- 25% delivery completion
- 25% on-time delivery
- 25% quality pass rate
- 25% buyer rating

Open disputes reduce the score. The score is descriptive and is not a credit score.

## Demand forecasting

The leader Forecast tab uses explainable calculations rather than a hidden model:

- Recent 30-day product demand
- Previous 30-day demand
- Active order backlog
- Demand trend percentage
- Seasonal adjustment for selected Indian product categories
- 15% stock-buffer recommendation
- Low, medium or high confidence based on recorded order history

Forecast results are decision support only and do not place purchases or automatically commit spending.

## Fair payment and payout model

The demo payment model uses a 25 / 25 / 50 milestone structure:

- 25% advance for stock and production setup
- 25% production milestone
- 50% final delivery milestone

Member payout releases are calculated proportionally from the work assignments and stage rates. The system records:

- Buyer milestone payments
- Stock reserve estimates
- Per-member release amounts
- Demo transaction references
- Ledger audit events

This is a demo ledger only. It does not move real money. Real payment-gateway settlement and member bank disbursement require provider credentials, KYC/compliance, verification, refunds, reconciliation and approval controls.

## WhatsApp integration

Twilio receives WhatsApp messages through `/whatsapp`.

The chatbot supports:

- Guided buyer order collection
- Buyer and member registration
- Language selection
- Task and earnings queries
- Quality and delivery actions
- Leader messages
- Leave requests
- Magic dashboard links
- Image, PDF and voice handling

WhatsApp outbound login OTPs and operational notifications use the Twilio REST API. The Twilio sandbox requires recipients to join the configured sandbox before receiving messages.

## Technology

- Python and FastAPI
- SQLAlchemy
- SQLite for local development
- PostgreSQL for hosted production
- Static HTML/CSS/JavaScript dashboards
- Twilio WhatsApp
- Groq for supported order-understanding and vision features
- Server-Sent Events with polling fallback
- Hash-chained database ledger
- Docker and Render deployment

## Project structure

```text
backend/
  auth.py          Phone login, OTP and session cookies
  bootstrap.py     Group, owner and demo seeding
  bot.py           WhatsApp command handling
  convo.py         Guided WhatsApp order flow
  db.py            SQLAlchemy models
  main.py          FastAPI routes and middleware
  notify.py        Twilio WhatsApp notifications
  svc.py           Shared role and business rules
  engine.py        Pricing and planning calculations
  quality/         Quality and AI assessment system
frontend/
  app/             Role dashboards
  assets/          Catalogue and interface assets
docs/              Current feature documentation
```

## Run locally

1. Copy `.env.example` to `.env`.
2. Set at least:

   ```text
   ENV=dev
   SECRET_KEY=<development-secret>
   DATABASE_URL=sqlite:///test_sakhi.db
   DEMO_DATA=1
   OWNER_PHONE=<registered-owner-phone>
   ```

3. Install dependencies and start:

   ```powershell
   .\start.bat
   ```

   From `backend/`:

   ```powershell
   python -m pip install -r requirements.txt
   python -m uvicorn main:app --host 0.0.0.0 --port 8000 --reload
   ```

4. Open:

   ```text
   http://localhost:8000/app/login.html
   ```

Sign-in requires an active registered database user. No hard-coded demo login bypass exists.

In development, SQLite is the default. Production requires PostgreSQL via `DATABASE_URL`; startup fails rather than silently using Render's temporary filesystem. The Render Blueprint in `render.yaml` provisions PostgreSQL. Production also needs `SECRET_KEY`, `PUBLIC_URL`, and verified Twilio webhook settings. See `.env.example` and `SECURITY.md`.

## Voice setup

Set these environment variables in `.env` or the Render dashboard:

```text
GROQ_API_KEY=
GROQ_STT_MODEL=whisper-large-v3
GROQ_MODEL=llama-3.3-70b-versatile
ASR_PROVIDER=groq
VOICE_ROUTER_LLM=1
```

Whisper transcribes voice notes, while rule-based routing answers common seller, buyer and leader questions from live database data. If `GROQ_API_KEY` is missing, rule-based answers still work and unknown questions receive a voice help message.

To test locally, start the app and send a Twilio WhatsApp voice note (an `.ogg`/Opus, `.mp3`, or `.m4a` file is supported). A successful Groq setup uses `whisper-large-v3`; check application logs for language/intent and provider status only. Missing or rejected keys are reported as `GROQ_API_KEY missing` or a status code such as `401`/`429`, never as the transcript or secret.

## Deploy on Render

The repository includes `render.yaml` for a Render web service and PostgreSQL database.

Configure these environment values:

```text
ENV=prod
SECRET_KEY=<generated-secret>
DATABASE_URL=<managed-postgresql-url>
PUBLIC_URL=<your-render-or-custom-domain>
TWILIO_ACCOUNT_SID=<Twilio-account-SID>
TWILIO_AUTH_TOKEN=<Twilio-auth-token>
TWILIO_WHATSAPP_NUMBER=whatsapp:+14155238886
SANDBOX_JOIN_PHRASE=<sandbox-join-phrase>
OWNER_PHONE=<leader-phone-with-country-code-or-10-digits>
OWNER_NAME=<leader-name>
OWNER_ROLE=leader
DEMO_DATA=1
OPEN_REGISTRATION=<1-for-demo-or-0-for-controlled-registration>
GROQ_API_KEY=<optional>
```

Set `DEMO_DATA=0` for a live deployment that must not add fictional users or orders.

For an existing PostgreSQL database, application startup with `DEMO_DATA=1` creates missing catalogue items, demo buyers, demo members and sample orders without duplicating existing records.

## Demo configuration

The demo seed includes:

- Real configured leader, buyer and member numbers
- Realistic sample buyers and members
- A populated catalogue
- Submitted, production, delivery, blocked, settled and closed orders
- Buyer payments and ratings
- Notices
- Leave requests
- Quality specifications
- Hash-chained ledger activity

The seed is for demonstration and must be disabled for a production rollout.

## Database

Core tables include:

- `groups`
- `users`
- `orders`
- `ledger`
- `otps`
- `catalogue_items`
- `chat_state`
- `convos`
- `rate_cards`
- `notices`
- `leave_requests`
- `buyer_payments`
- `buyer_ratings`
- `quality_samples`
- `quality_specs`
- `magic_links`
- `access_log`
- `member_concerns`

SQLAlchemy `create_all` and startup schema checks add missing application tables and columns for existing databases.

## API overview

The role-protected API includes:

- `/api/auth/request-otp`
- `/api/auth/verify`
- `/api/buyer/home`
- `/api/buyer/groups`
- `/api/buyer/groups/{id}/passport`
- `/api/buyer/products`
- `/api/buyer/orders`
- `/api/buyer/orders/form`
- `/api/buyer/orders/{id}/counter`
- `/api/buyer/orders/{id}/payment/demo`
- `/api/leader/overview`
- `/api/leader/passport`
- `/api/leader/demand-forecast`
- `/api/leader/catalogue`
- `/api/leader/team`
- `/api/leader/members`
- `/api/leader/orders/{id}/ready`
- `/api/leader/orders/{id}/dispatch`
- `/api/leader/orders/{id}/payout`
- `/api/leader/orders/{id}/counter/{decision}`
- `/api/seller/home`
- `/api/seller/tasks`
- `/api/seller/earnings`
- `/api/officer/summary`
- `/whatsapp`
- `/readyz`

Business rules remain server-side. The frontend does not determine authorization or money totals.

## Security and privacy

Important implementation protections:

- OTP codes are hashed
- OTP expiry, attempt limits and hourly request limits
- Unknown login numbers receive the same response
- HttpOnly, signed session cookies
- Server-side role and group authorization
- Buyer privacy from production plans and member pay
- Leader-only private notes
- Officer-only private member concerns
- Twilio webhook signature validation in production
- Append-only, hash-chained audit ledger
- Ledger verification
- Exact Decimal calculations for supported pricing and payout logic
- HTML escaping in dashboards

Before a real government or financial deployment, add legal review, independent security testing, real gateway KYC, bank reconciliation, central monitoring, backup/restore drills, CSRF review and a formal data-retention and deletion policy.

See [SECURITY.md](SECURITY.md) for more details.

## Testing

Install development dependencies:

```powershell
python -m pip install -r backend/requirements-dev.txt
```

Run tests from the repository root or backend directory:

```powershell
cd backend
python -m pytest -q
```

Validate frontend JavaScript:

```powershell
node --check frontend/app/js/buyer-dashboard.js
node --check frontend/app/js/seller-dashboard.js
node --check frontend/app/common.js
```

## Current documentation

- [Dashboard behavior](docs/DASHBOARDS_CURRENT.md)
- [WhatsApp chatbot behavior](docs/CHATBOT_CURRENT.md)
- [Bot operations](docs/BOT_CURRENT.md)
- [Security](SECURITY.md)
