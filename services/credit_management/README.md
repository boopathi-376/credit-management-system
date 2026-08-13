# Credit Management System

A deterministic loan origination and servicing engine for `core_bank` — FastAPI +
SQLAlchemy + Pydantic, one plugin per product, sitting on top of the existing
`core`/`lending`/`payments`/`general_ledger` schema in the `core_bank` PostgreSQL
database. Built from `Credit_Management_System_SDS_Claude.md`.

The deterministic core — origination, decisioning, pricing, servicing, and the
REST API — is reachable directly over HTTP, and is also fronted by a
conversational intake layer (`app/chat/`): a local Ollama model (Qwen2.5, tool
calling) that gathers application fields through natural conversation and
calls the exact same `WorkflowService`/`OfferService` methods a direct HTTP
caller would. The model never sees or sets a decision, status, rate, or score
— it only fills structured tool-call arguments; `route()` and the service
layer remain the sole decision-maker, per the architecture's own design. See
`app/chat/agent.py` for the enforced boundary.

## Run it

```
cd services/credit_management
pip install -r requirements.txt          # or use the repo's shared .venv
cp .env.example .env                     # fill in the real DATABASE_URL/password
ollama serve                             # local model server for the chat layer
ollama pull qwen2.5:7b                   # first run only
uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000/docs` for interactive API docs, or run the chat
frontend (`cd frontend && npm install && npm run dev`) at `http://localhost:5173`
for the conversational UI.

## Test it

```
pytest -q
```

37 tests, all isolated from the real database — see `tests/conftest.py`: every
test runs inside a SAVEPOINT nested in an outer transaction that's rolled back
at teardown, so a test's `session.commit()` calls never actually persist,
however many services or repositories they touch.

## Architecture

```
API (FastAPI)  ->  Service layer (persistence + audit + state machine)
                          |
                          v
                 core_engine.workflow_engine.route()   <- the ONE sanctioned
                          |                                entry point into
                          v                                a plugin
                    Plugin Registry
                          |
                          v
              Product Plugin (schema -> validation -> rules
                     -> financial -> decision -> pricing -> offer)
```

- **`app/core_engine/`** — the product-agnostic core: plugin contract/registry/router,
  shared pure-math (EMI/FOIR/DTI/LTV/amortization), the decision shape every
  product shares, state machines, typed exceptions, deterministic rationale text.
- **`app/plugins/{personal,home,vehicle,education}_loan/`** — one package per
  product, each owning its own schema/validation/rules/financial/decision/pricing/offer/workflow.
  Adding a fifth product is one new package plus one registry line — nothing
  else changes.
- **`app/repositories/`** — the only layer that knows table/column names or
  writes SQLAlchemy queries. Aggregate-shaped, not table-shaped (`LoanRepository`
  owns a loan's schedule/guarantors/collateral as one unit). Never commit —
  only the service layer decides when a unit of work is done.
- **`app/services/`** — the transaction boundary. `WorkflowService` (submission),
  `HumanReviewService` (resolves REFER), `OfferService` (accept/decline),
  `DisbursementService` (creates the loan, posts the ledger transaction,
  idempotent), `PaymentService` (repayment + foreclosure, pessimistic-locked
  on the loan row).
- **`app/api/`** — thin FastAPI routers; each handler parses the request, calls
  one service method, maps the result. All behavior lives below this layer.

## Design decisions worth knowing about

- **FOIR/DTI/LTV are never persisted as columns.** They're computed at request
  time and, when a decision needs an audit trail, logged into `audit.audit_logs`
  as part of that decision's JSON payload — never a cached ratio that can drift
  from the numbers it was computed from.
- **Pricing is computed for both APPROVE and REFER**, not only APPROVE — a
  REFER means every rule passed but FOIR was in the middle band, so the terms
  are real and ready; a human reviewer approving later doesn't need anything
  re-derived, because `WorkflowService` already persisted the offer.
- **Money columns are `Numeric(..., asdecimal=False)`** — SQLAlchemy would
  otherwise hand back `Decimal`, which doesn't mix with the `float` arithmetic
  `calculations.py` uses throughout. One consistent numeric type end to end;
  `calculations.py`'s rounding still goes through `Decimal` internally at the
  point that matters (final currency rounding).
- **`VEHICLE_LOAN` vs `AUTO_LOAN`**: the spec names the product "Vehicle Loan";
  `master.products.product_code` in the already-seeded database is `AUTO_LOAN`.
  Rather than rename data or leak the mismatch into the shared `ProductCode`
  enum, `ProductPlugin.db_product_code` overrides per-plugin — only
  `VehicleLoanPlugin` sets it.
- **Employment-tenure floor consolidated to one constant.** The reference
  architecture checked it twice (once for salaried in `rules.py`, once for
  self-employed in `validation.py`) against two independently-set numbers
  that always happened to be equal. Here it's one named constant, checked once.
- **Locking**: `Account.ledger_balance` is updated by the database's own
  trigger via a single atomic `UPDATE ... SET balance = balance + :x` — never
  read-then-written by application code, so it's race-safe by construction.
  `Loan.outstanding_principal` *is* read-modify-written from Python during
  payment recording, so `LoanRepository.get_for_update()` takes a `SELECT ...
  FOR UPDATE` row lock for that one transaction.
- **Idempotency**: disbursement is idempotent on `application_number` (a
  second call returns the existing loan). Payments are idempotent on the
  caller-supplied `reference`, which becomes `payments.transactions.txn_reference`
  — already `UNIQUE` in the database, so a retried call after a timeout can
  never post twice.

## What's deliberately not here

- `Update` on a draft application — `WorkflowService.submit_application` creates
  and processes an application in one call; there's no draft-editing flow to update.
- A scheduler for the expiry sweep (`EXPIRED` for untouched applications/offers,
  `OVERDUE`/`NON_PERFORMING` aging) — the state machine supports these
  transitions and `ApplicationRepository`/`OfferRepository` already have the
  query methods (`list_expiry_candidates`) a scheduled job would call; the job
  itself isn't wired up yet.
