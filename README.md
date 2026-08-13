# Core Bank

A synthetic core-banking data platform (one Postgres database, 9+ schemas, 48+ tables) plus one live application built on top of it: a **Credit Management System** — a deterministic loan-origination/servicing engine with a REST API, a React chat frontend backed by a local LLM (Ollama) for conversational intake, and an offline ML pipeline that trains an informational probability-of-default model. Everything below was compiled by reading the actual code (not any pre-existing docs in the repo), and describes what the system does and how it actually executes.

---

## 1. Repository layout

```
core_bank/
├── database/
│   ├── docker/                    docker-compose.yml + .env for the Postgres container
│   ├── migrations/                001 (core schema), 002 (credit-mgmt extensions), 003 (chat sessions)
│   └── seeders/
│       ├── generate_data.py       synthetic data generator for all 48 tables (deterministic, seed=42)
│       └── credit/                affordability/rules/validation helpers used only by the generator,
│                                   to produce internally-consistent synthetic loan outcomes
├── ml/
│   ├── pd_model/
│   │   ├── extract_features.py    pulls a leakage-safe PD training set out of Postgres -> CSV
│   │   └── train.py               trains/evaluates several classifiers, saves the best one
│   ├── data/training/pd_dataset.csv
│   └── models/{pd_model,credit_risk_model}.joblib
└── services/
    └── credit_management/         the live application (FastAPI backend + React frontend)
        ├── app/
        │   ├── main.py             FastAPI app, lifespan, routers, exception handlers
        │   ├── config.py           Settings (env-driven)
        │   ├── database.py         SQLAlchemy engine/session
        │   ├── scheduler.py        APScheduler background jobs (expiry sweep, chat cleanup)
        │   ├── api/                thin HTTP routers
        │   ├── core_engine/        framework-free domain layer (state machines, calculations, plugin contract)
        │   ├── plugins/            one package per loan product (the actual underwriting logic)
        │   ├── services/           use-case orchestration + transaction boundary + audit
        │   ├── repositories/       persistence, no business logic, never commits
        │   ├── models/             SQLAlchemy ORM mapped onto the shared Postgres schemas
        │   ├── schemas/            Pydantic request/response DTOs
        │   └── chat/               LLM tool-calling agent, Ollama client, session store, risk-model bridge
        ├── tests/                  pytest suite (transactional, rolled back per test)
        └── frontend/               React + Vite + Tailwind chat UI
```

---

## 2. High-level architecture

The system is a layered / clean architecture with one hard rule enforced by construction, not convention: **only deterministic code ever decides APPROVE / REFER / DECLINE.** The LLM (chat) and the ML model (risk estimate) can only read data and submit applicant-supplied inputs through the same code path a form-based UI would use; neither can write a decision, a rate, or a status.

```
┌─────────────────────────────── Presentation ───────────────────────────────┐
│  REST API (app/api/*.py, thin)          Chat (app/chat — LLM tool-calling) │
│  applications / loans / products /      ChatAgent loop -> execute_tool()   │
│  customers routers                      -> same services below            │
└───────────────┬──────────────────────────────────┬─────────────────────────┘
                │                                    │
                ▼                                    ▼
┌───────────────────────────── Application / Use-case layer ─────────────────┐
│  app/services/*.py — owns the transaction boundary + audit trail            │
│  WorkflowService · OfferService · DisbursementService ·                     │
│  PaymentService · HumanReviewService                                        │
└───────────────┬───────────────────────────────────────────────────────────┘
                │  route(product_code, ...)
                ▼
┌───────────────────────────── Domain / core engine (framework-free) ────────┐
│  app/core_engine/ — workflow_engine.route() -> plugin_registry.get()        │
│  -> Plugin.process()   |  state_machine.py (Application/Loan graphs)        │
│  calculations.py (EMI/FOIR/DTI/LTV) · decision_logic.py · rationale.py      │
└───────────────┬───────────────────────────────────────────────────────────┘
                │  one plugin per product
                ▼
┌───────────────────────────── Product plugins ──────────────────────────────┐
│  app/plugins/{personal,home,vehicle,education}_loan/                        │
│  schema -> validation -> rules -> financial -> decision -> pricing -> offer │
└───────────────┬───────────────────────────────────────────────────────────┘
                │
                ▼
┌───────────────────────────── Infrastructure ────────────────────────────────┐
│  app/repositories/*.py (persistence, no commits) -> app/models/*.py (ORM)   │
│  -> Postgres (core_bank DB: master/core/payments/lending/general_ledger/…)  │
└───────────────────────────────────────────────────────────────────────────┘
```

Dependency direction only ever points downward. Routers never import a plugin; plugins never import a repository or touch the database directly (`db` is passed in read-only, for `customer_context.py` to query verified facts). Repositories never call `commit()` — the service method that opened the unit of work does, once, at the end.

---

## 3. The database (`core_bank` Postgres instance)

One database, multiple schemas, each with a clear ownership boundary:

| Schema | Owner / write access | Purpose |
|---|---|---|
| `master` | reference data (products, currencies, FX, rate indices, sanctions list) | read-only to the credit-management service |
| `core` | core banking platform | customers, KYC, employment, income, accounts, branches, employees — **read-only** to this service (it verifies facts here, never trusts the applicant's self-reported form) |
| `payments` | this service, via `LedgerRepository` only | `transactions` — every money movement |
| `general_ledger` | this service, via `LedgerRepository` only | `chart_of_accounts`, `gl_mapping`, `journal_entries` — double-entry postings; a DB trigger (`trg_apply_journal_entry`) keeps `core.accounts.ledger_balance`/`available_balance` live as entries are inserted — the *only* computed column in the schema, and it's arithmetic bookkeeping, not a model output |
| `lending` | **owned by this service** | `loan_applications`, `application_reviews`, `loan_offers`, `loans`, `loan_guarantors`, `collateral`, `repayment_schedule`, `loan_payments`, `collections`, `recovery`, `write_off` |
| `audit` | **owned by this service** | `audit_logs` — append-only; every decision and state transition is logged here before the caller gets a response |
| `chat` | **owned by this service** | `sessions` — persisted chat transcripts + which customer a session has verified itself as, added by migration 003 so conversations survive restarts and work across multiple workers |
| `security`, `deposits`, `notification` | core banking platform | not used by the credit-management service |

Migrations run in order: `001_initial_schema.sql` (9 schemas, 48 tables, FKs, indexes, the ledger trigger) → `002_credit_management_extensions.sql` (widens `loan_applications.status`, adds `application_reviews`/`loan_offers`, adds lifecycle timestamp columns) → `003_chat_sessions.sql` (adds the `chat` schema).

---

## 4. Core engine primitives (`app/core_engine/`)

Framework-free, no I/O except `customer_context.py` (a read query). Shared by every plugin so the four products can't independently drift on the same math or the same decision shape.

- **`enums.py`** — `ProductCode`, `ApplicationStatus` (with `is_terminal`), `LoanStatus`, `DecisionOutcome` (APPROVE/REFER/DECLINE), `ReviewStatus`, `OfferStatus`. All `str` enums, so they serialize cleanly to/from Postgres VARCHAR columns.
- **`state_machine.py`** — two explicit `{from_state: {allowed to_states}}` graphs:
  - **Application**: `DRAFT → SUBMITTED → {REJECTED_INVALID_INPUT | FINAL_APPROVED | FINAL_DECLINED | PENDING_REVIEW}`, `PENDING_REVIEW → {FINAL_APPROVED | FINAL_DECLINED}`, `FINAL_APPROVED → DISBURSED`, plus `WITHDRAWN`/`EXPIRED` reachable from every non-terminal state. Terminal states: `REJECTED_INVALID_INPUT`, `FINAL_DECLINED`, `DISBURSED`, `DECLINED_BY_APPLICANT`, `WITHDRAWN`, `EXPIRED`.
  - **Loan**: `ACTIVE ⇄ OVERDUE`, `OVERDUE → NON_PERFORMING`, either can `→ CLOSED`, `NON_PERFORMING → WRITTEN_OFF`.
  - `assert_allowed(from, to)` raises `InvalidStateTransition` on any illegal move — every status write in the codebase goes through this.
- **`application_transitions.py`** — `transition_application()` is the *only* function anywhere that sets `LoanApplication.status`. It calls `assert_allowed`, sets the status, and touches `updated_at`.
- **`calculations.py`** — pure math shared by all four products: `calculate_emi`, `calculate_foir`, `calculate_dti`, `calculate_ltv`, `generate_amortization_schedule` (the last installment absorbs rounding drift so the schedule sums exactly to principal).
- **`decision_logic.py`** — `decide(rule_results, foir, auto_approve_max, refer_max)`: any failed rule → DECLINE regardless of FOIR; else FOIR ≤ auto-approve band → APPROVE; else FOIR ≤ refer band → REFER; else DECLINE. Only the two FOIR thresholds differ per product.
- **`rationale.py`** — deterministic, template-based explanation text (not an LLM call) — the "why" attached to every decision.
- **`customer_context.py`** — `load_customer_financial_context()` assembles a `CustomerFinancialContext` (age, KYC status, PEP flag, verified monthly income, employment type/tenure, existing bank EMI) strictly from `core.*` tables — verified operational fact, never the applicant's self-reported numbers. Only product-specific facts a bank has no other source for (credit score, other-lender debt, property/vehicle details) come from the submitted payload.
- **`dto.py`** — `FieldError`, `RuleCheckResult`, `FinancialSnapshot`, `PricingResult`, and the plugin's single return type `PluginResult` (frozen Pydantic model).
- **`plugin_base.py` / `plugin_registry.py` / `workflow_engine.py`** — the plugin contract (`ProductPlugin.process(raw_application, customer_id, db) -> PluginResult`), a lookup table from `ProductCode` to plugin instance, and `route()`, the one sanctioned entry point every channel (REST, chat) must call.
- **`exceptions.py`** — typed exceptions (`UnknownProductCode`, `ApplicationValidationError`, `InvalidStateTransition`, `DuplicateOperationError`, `CustomerNotFound`, `InsufficientFundsOrFrozenAccount`) caught at specific boundaries and mapped to clean HTTP responses in `app/main.py`.

---

## 5. The plugin pipeline (one package per product)

Each of `app/plugins/{personal_loan, home_loan, vehicle_loan, education_loan}/` implements the exact same stage shape, orchestrated by that package's own `workflow.py`:

| Stage | File | Responsibility |
|---|---|---|
| 01 | `schema.py` | Pydantic input model — loose sanity bounds only (types/ranges a human could never legitimately violate); business eligibility is *not* checked here |
| — | `workflow.py` | Orchestrates stages 03→11 in order — the only file that knows the sequence |
| 03 | `validation.py` | Cross-field structural checks (e.g. home/vehicle: amount ≤ asset value; education: moratorium ≥ course duration) |
| 04 | `rules.py` | Business eligibility — a list of `RuleCheckResult`; any failure forces DECLINE regardless of FOIR |
| 05 | `financial.py` | EMI/FOIR/DTI(/LTV) at a flat *indicative* rate, using `core_engine.calculations` |
| 06 | `decision.py` + `core_engine/rationale.py` | `decide()` with the product's own FOIR bands, then templated rationale text |
| 10 | `pricing.py` | Real, banded rate card — only runs on APPROVE/REFER |
| 11 | `offer.py` | Assembles final customer-facing offer terms from stage 10's pricing |

`ProductPlugin.process()` never lets an exception escape — a validation failure is caught and returned as `PluginResult(is_valid=False, validation_errors=[...])`, never raised past the plugin boundary.

### Product comparison

| | Personal Loan | Home Loan | Vehicle Loan | Education Loan |
|---|---|---|---|---|
| DB product code | `PERSONAL_LOAN` | `HOME_LOAN` | `AUTO_LOAN` (seeded before spec naming; plugin code stays `VEHICLE_LOAN`) | `EDUCATION_LOAN` |
| Qualified on | applicant | applicant | applicant | **co-applicant** (student contributes no income/credit fields at all) |
| Tenure (months) | 6–84 | 12–360 | 6–84 | 12–180, must be ≥ moratorium |
| Age bounds | 21–60 | 21–65 | 21–60 | applicant 17–30 |
| Min monthly income | ₹15,000 | ₹25,000 | ₹18,000 | co-applicant ₹20,000 |
| Min credit score | 650 | 700 | 650 | co-applicant 650 |
| Min employment tenure | 1.0y | 2.0y | 1.0y | n/a |
| Amount ceiling | 120× monthly income | LTV ≤ 80% | LTV ≤ 85%, vehicle age ≤ 8y | 10× co-applicant annual income, hard cap ₹40,00,000 |
| Indicative rate (stage 05) | 14.0% | 9.0% | — (LTV/age banded) | 10.0% |
| Auto-approve / refer FOIR | ≤50% / ≤65% | ≤45% / ≤60% (strictest) | ≤50% / ≤65% | ≤55% / ≤70% (loosest) |
| Pricing bands (stage 10) | credit-score bands, 11.5%–16.5% | LTV bands, 8.00%–9.25% | vehicle-age bands, 9.5%–13.5% | amount bands, 8.75%–10.5%, collateral auto-required above ₹7.5L |
| Extra structural check | none (unsecured) | amount ≤ property value | amount ≤ vehicle value | moratorium ≥ course duration |

All four also share an `individual_customer_only` rule (a non-INDIVIDUAL `core.customers.customer_type` short-circuits straight to that failure plus the KYC check, skipping personal-record-derived rules that don't apply) and a `kyc_verified` rule (`core.customer_kyc.kyc_status == "VERIFIED"`).

---

## 6. Service layer — orchestration, persistence, audit

`app/services/*.py` is where transactions are opened and committed, and where every state-changing action gets an `audit.audit_logs` entry before the caller sees a response.

- **`WorkflowService.submit_application`** — creates the `DRAFT` application, transitions it to `SUBMITTED`, calls `workflow_engine.route()`, then applies the result:
  - invalid input → `REJECTED_INVALID_INPUT`
  - DECLINE → `FINAL_DECLINED`
  - REFER → `PENDING_REVIEW` + creates an `ApplicationReview`, **and** creates a `LoanOffer` immediately if pricing was computable (rules passed, only FOIR pushed it into REFER)
  - APPROVE → `FINAL_APPROVED` + creates a `LoanOffer`
  One committed transaction; audit-logged either way.
- **`HumanReviewService.resolve`** — the only way a `PENDING_REVIEW` application moves forward. Approves → `FINAL_APPROVED` (requires the offer `WorkflowService` already created — if missing, that's a hard error, not silently priced here). Declines → `FINAL_DECLINED` + declines any active offer.
- **`OfferService.accept` / `.decline`** — applicant-facing offer actions. `accept()` refuses while the application is still `PENDING_REVIEW` (a REFER's offer exists before a human has signed off — accepting it early would leave `HumanReviewService.resolve()` with nothing to promote).
- **`DisbursementService.disburse`** — idempotent on `application_number` (retry-safe: returns the existing loan if one already exists). Requires `FINAL_APPROVED` + an accepted offer + a disbursable (`ACTIVE`) account belonging to the customer + `VERIFIED` KYC — a strong credit decision never overrides an account-state or KYC block. Creates the `Loan` + full amortization schedule (`LoanRepository.create_from_offer`), posts the disbursement through `LedgerRepository` (double-entry, idempotent on `txn_reference`), transitions the application to `DISBURSED`.
- **`PaymentService.record_payment`** — takes a pessimistic row lock (`LoanRepository.get_for_update`) so concurrent payments on the same loan can't race on `outstanding_principal`. Idempotent on `reference`. Allocates the payment against pending installments oldest-first; an installment is only marked `PAID` once the sum of every payment ever recorded against it reaches its `total_due` — a partial payment reduces `outstanding_principal` proportionally but leaves the installment `PENDING`. Auto-transitions the loan to `CLOSED` once no installment remains pending, or back to `ACTIVE` from `OVERDUE`/`NON_PERFORMING` once the next pending installment is no longer overdue.
- **`PaymentService.request_foreclosure`** — pays off the full `outstanding_principal` in one ledger posting, marks every pending installment `PAID`, closes the loan.

`LedgerRepository.post()` is the *only* place a `payments.transactions` / `general_ledger.journal_entries` row is ever created — both disbursement and repayment funnel through it, and it's idempotent by `txn_reference` uniqueness.

---

## 7. Execution flows

### 7.1 Submit an application (REST)

```
POST /applications {customer_id, product_code, application, actor}
  -> WorkflowService.submit_application
       -> ApplicationRepository.create()                    [status=DRAFT]
       -> transition_application(SUBMITTED)
       -> workflow_engine.route(product_code, ...)
            -> plugin_registry.get(product_code)
            -> Plugin.process()
                 -> load_customer_financial_context(customer_id, db)   [reads core.* only]
                 -> workflow.run(raw_application, ctx)
                      01 schema -> 03 cross-field -> 04 rules -> 05 financial
                      -> 06 decide + rationale -> [10 pricing -> 11 offer, if APPROVE/REFER]
                 -> PluginResult
       -> _apply_result(): transition_application(...) per outcome,
          create ApplicationReview and/or LoanOffer as needed
       -> AuditRepository.log(...)
       -> db.commit()
  <- 201 SubmissionResultResponse {application, is_valid, decision, rule_results, financial, rationale}
```

### 7.2 Human review → approve/decline

`POST /applications/{number}/review {approved, reviewer_id, comments}` → `HumanReviewService.resolve()` → resolves the pending `ApplicationReview`, transitions the application (`FINAL_APPROVED`/`FINAL_DECLINED`), audit-logs, commits.

### 7.3 Offer accept → disbursement

```
POST /applications/{number}/offer/accept  -> OfferService.accept()   [offer: ACTIVE -> ACCEPTED]
POST /applications/{number}/disburse
  -> DisbursementService.disburse()
       -> LoanRepository.create_from_offer()   [creates Loan + full amortization schedule]
       -> LedgerRepository.post(LOAN_DISBURSEMENT)   [double-entry, idempotent]
       -> transition_application(DISBURSED)
       -> audit log, commit
```

### 7.4 Repayment / foreclosure

`POST /loans/{account}/payments` → `PaymentService.record_payment()` (row-locked, idempotent, proportional partial-payment allocation, auto loan-status transition). `POST /loans/{account}/foreclose` → `PaymentService.request_foreclosure()` (pays off `outstanding_principal` in full, closes the loan).

### 7.5 Withdrawal

`POST /applications/{number}/withdraw?customer_number=...` — requires the caller to prove ownership by supplying the *owning* customer's `customer_number` (checked against `application.customer_id`) before `WorkflowService.withdraw_application()` runs.

### 7.6 Background scheduler (`app/scheduler.py`)

An in-process `APScheduler` (UTC-pinned) started in `app.main`'s FastAPI lifespan, running two jobs on their own thread pool:
- **Expiry sweep** (every `expiry_sweep_interval_hours`, default 1h): non-terminal applications past `expires_at` → `EXPIRED`; `ACTIVE` offers past `expires_at` → `EXPIRED`.
- **Chat session cleanup** (every `chat_session_cleanup_interval_hours`, default 24h): deletes `chat.sessions` rows untouched for 30 days.

### 7.7 Conversational intake (chat)

```
Frontend: POST /chat/session                      -> {session_id}   (stored in localStorage)
Frontend: POST /chat/message {session_id, message} -> SSE stream
  api/chat.py opens its OWN DB session (outlives the FastAPI dependency-injected
  one, which FastAPI tears down as soon as the StreamingResponse object is
  constructed — before the generator has actually run)
  -> ChatAgent.handle_message()
       loop (max 8 iterations):
         -> OllamaClient.chat_stream(messages, tools=TOOL_DEFINITIONS)   [local Ollama, qwen2.5:7b]
         -> if the model emits tool_calls:
              read-only tools (list_products, get_application_status,
              estimate_default_risk) run CONCURRENTLY, each on its own short-lived
              DB session; mutating tools (lookup_customer, submit_*_application,
              accept_offer, decline_offer) run sequentially on the request's own
              session, each offloaded to a worker thread via anyio.to_thread
              -> execute_tool() dispatches to app/chat/tools.py handlers, which call
                 WorkflowService / OfferService — the SAME deterministic engine the
                 REST API uses. No tool exists that lets the model set a decision,
                 status, rate, or score.
              -> tool results appended to the conversation, loop continues
         -> else: no tool_calls -> stream the reply text back over SSE, done
  session_store persists the full transcript to chat.sessions after every mutation
  conversation_logger appends a plaintext audit copy to logs/chat/<session_id>.log
```

Authorization model: a chat session has no real login. Once `lookup_customer` binds a session to a `customer_id` (`session_store.bind_customer`), every subsequent mutating tool call in that session is checked against that bound identity (`_require_session_owns_application` / `_bind_or_check_session_customer`) — a session can never act on a different customer's application, even if the model is told or guesses a different `customer_number`/`application_number`.

`estimate_default_risk` is the one tool backed by the ML model (`app/chat/risk_model.py`) rather than the deterministic engine — its result is explicitly never persisted (not to the DB, not to the chat log) and the system prompt requires the assistant to relay it with a disclaimer, never as the actual outcome.

### 7.8 API reference

| Method & path | Backing service |
|---|---|
| `POST /applications` | `WorkflowService.submit_application` |
| `GET /applications/{number}` | `ApplicationRepository.get_by_number` |
| `POST /applications/{number}/withdraw` | `WorkflowService.withdraw_application` |
| `POST /applications/{number}/review` | `HumanReviewService.resolve` |
| `GET /applications/{number}/offer` | `OfferRepository` |
| `POST /applications/{number}/offer/accept` \| `/decline` | `OfferService` |
| `POST /applications/{number}/disburse` | `DisbursementService.disburse` |
| `GET /loans/{account}` | `LoanRepository.get_by_account_number` |
| `GET /loans/{account}/schedule` | `Loan.repayment_schedule` |
| `POST /loans/{account}/payments` | `PaymentService.record_payment` |
| `POST /loans/{account}/foreclose` | `PaymentService.request_foreclosure` |
| `GET /products` | `ProductRepository` |
| `GET /products/{code}/rules` | reads live constants from the plugin's own `rules.py`/`decision.py` |
| `POST /utils/emi` | `core_engine.calculations.calculate_emi` |
| `GET /customers/{number}` | aggregated profile (accounts + applications + loans) |
| `GET /reviews/pending` | `ReviewRepository.list_pending` |
| `POST /chat/session` | new session |
| `POST /chat/message` | `ChatAgent` (SSE stream) |
| `GET /chat/session/{id}/history` \| `DELETE /chat/session/{id}` | `session_store` |
| `GET /health` | liveness |

---

## 8. Frontend (`services/credit_management/frontend/`)

A small React 19 + Vite + Tailwind chat UI (`App.tsx`, `api.ts`, `components/`). Persists `session_id` and the bound `customer_number` in `localStorage`; on load, replays history via `/chat/session/{id}/history` or starts a fresh session. `sendMessage()` reads the SSE stream frame-by-frame, appending `delta` events to a live "streaming" bubble and replacing it on `done`. No build/business logic lives here — it is purely a thin client over the chat API.

---

## 9. ML pipeline (`ml/`)

- **`ml/pd_model/extract_features.py`** — pulls a training set from `lending.loans`/`loan_applications` (only *mature* loans — ≥365 days since disbursement, so a 12-month outcome is actually observable). Target `default_12m`: 1 if the loan hit 90+ DPD or was written off within its first 365 days, 0 if it reached 365 days clean, excluded entirely if not yet mature. Every feature is read from `application_payload` (values the decision engine actually used *as of that application's own date*, populated by the seeder) — never re-derived, to avoid a second, driftable implementation of "as-of" logic. Guards at import time against leakage columns (`loan_status`, `overdue_days`) ever appearing in the query. Writes `ml/data/training/pd_dataset.csv`.
- **`ml/pd_model/train.py`** — trains logistic regression / random forest / hist-gradient-boosting / XGBoost / LightGBM on a strictly chronological 70/15/15 split, model-selects on validation PR-AUC, reports ROC-AUC/PR-AUC/KS/Gini/Brier/calibration plus SHAP feature importance, refits on train+val, saves to `ml/models/credit_risk_model.joblib`. The code's own docstring is explicit that this substantially *recovers* the synthetic generator's known labeling rule rather than discovering transferable real-world risk signal — useful as a pipeline/label-consistency check, not a production model.
- **`app/chat/risk_model.py`** — the only consumer wired into the live service, loading a *separate*, smaller/older bundle (`ml/models/pd_model.joblib`) for the `estimate_default_risk` chat tool. Training this richer model does **not** automatically update what the chat tool scores against — that repointing is a deliberate follow-up, not a side effect of running `train.py`.

---

## 10. Synthetic data generation (`database/seeders/`)

`generate_data.py` populates all 48 tables with a deterministic (seed 42), internally consistent, purely synthetic dataset — reference data → organization → customers → relationships → 2 years of transaction history → derived lending/deposit/security records, in FK dependency order. `database/seeders/credit/{affordability,rules,validation}.py` implement a *separate* synthetic decision engine used only to produce realistic historical loan outcomes for seeding — it deliberately reuses the live service's own `core_engine.calculations` functions (pure stdlib, no framework dependency) rather than reimplementing EMI/FOIR/DTI/LTV a second time, but its rules/validation are its own (this is generator logic, not the live underwriting engine).

---

## 11. Running the system end to end

```bash
# 1. Start Postgres
cd database/docker
cp .env.example .env   # if present; otherwise create one — needs POSTGRES_PASSWORD at minimum
docker compose up -d

# 2. Apply migrations (in order)
psql "$DATABASE_URL" -f ../migrations/001_initial_schema.sql
psql "$DATABASE_URL" -f ../migrations/002_credit_management_extensions.sql
psql "$DATABASE_URL" -f ../migrations/003_chat_sessions.sql

# 3. Seed synthetic data
cd ../seeders
python generate_data.py

# 4. Backend
cd ../../services/credit_management
python -m venv .venv && source .venv/Scripts/activate   # Windows Git Bash
pip install -r requirements.txt
cp .env.example .env    # set DATABASE_URL to match the docker-compose port/credentials
uvicorn app.main:app --reload --port 8000

# 5. (Optional, for chat) local Ollama
ollama serve
ollama pull qwen2.5:7b

# 6. Frontend
cd frontend
npm install
npm run dev              # Vite dev server, proxies to http://localhost:8000

# 7. (Optional) train/refresh the PD model — needs enough matured (365+ day-old) disbursed loans
cd ../../../ml/pd_model
python extract_features.py
python train.py
```

Health check: `GET http://localhost:8000/health`. API docs: `http://localhost:8000/docs` (FastAPI auto-generated).

### Tests

```bash
cd services/credit_management
pytest
```

`tests/conftest.py` wraps every test in an outer transaction with `join_transaction_mode="create_savepoint"` — a service under test can call `session.commit()` freely (it becomes a `SAVEPOINT`), and the outer transaction is rolled back at teardown, so nothing persists to the real database. Coverage spans `test_calculations.py` (pure math), `test_state_machine.py`, `test_plugins.py` (all four products' pipelines), `test_services.py`, `test_repositories.py`, `test_api.py`, `test_scenarios.py` (end-to-end flows), and `test_chat_conversations.py` (the agent loop and tool dispatch).

---

## 12. Configuration (`app/config.py`, env-driven via `.env`)

| Setting | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | — (required) | SQLAlchemy connection string |
| `LOG_LEVEL` | `INFO` | |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` / `DB_POOL_TIMEOUT_SECONDS` | 10 / 20 / 30 | connection pool sizing (chat + REST traffic share one pool) |
| `DB_STATEMENT_TIMEOUT_MS` / `DB_LOCK_TIMEOUT_MS` | 30000 / 10000 | Postgres-side bounds so a stuck transaction can't starve the pool |
| `APPLICATION_EXPIRY_DAYS` | 30 | how long a non-terminal application may sit before the expiry sweep expires it |
| `OFFER_VALIDITY_DAYS` | 15 | how long a generated offer stays `ACTIVE` |
| `EXPIRY_SWEEP_INTERVAL_HOURS` | 1 | scheduler cadence for the expiry sweep |
| `CHAT_SESSION_CLEANUP_INTERVAL_HOURS` | 24 | scheduler cadence for stale-session cleanup |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | local Ollama server for chat |
| `OLLAMA_MODEL` | `qwen2.5:7b` | must support tool calling |
| `OLLAMA_NUM_CTX` | 8192 | Ollama's default (4096) is too small once the system prompt + tool schemas + a few conversation turns are in play |

---

## 13. Design invariants worth knowing before changing anything

- **The decision boundary is structural, not a prompt.** Every write path — REST or chat — funnels through `workflow_engine.route()` → `Plugin.process()`. Nothing outside `core_engine`/`plugins` can produce a `DecisionOutcome`.
- **Every status write goes through a state machine.** `transition_application()` is the only place `LoanApplication.status` is set; `PaymentService._transition_loan` is the only place `Loan.loan_status` is set outside creation. Both assert against `state_machine.py`'s graphs first.
- **Repositories never commit.** `db.add()` + `db.flush()` only — the calling service method owns the transaction and commits once, so multiple repositories can participate in one atomic unit of work.
- **Money movement is always double-entry, through one place.** `LedgerRepository.post()` is the only writer of `payments.transactions`/`general_ledger.journal_entries`, and it's idempotent by `txn_reference`.
- **Verified facts over self-reported ones.** Income, employment, KYC, and existing bank obligations come from `core.*` (`customer_context.py`); only genuinely externally-sourced data (credit score, other-lender debt, collateral details) comes from the applicant's submitted payload.
- **Every decision and transition is audit-logged before the caller gets a response** (`AuditRepository.log`, same transaction, same commit).
