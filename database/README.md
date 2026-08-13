# Core Banking Data Platform — local database

A live PostgreSQL 16 instance running in an isolated Docker container, populated with
internally-consistent synthetic data across all 48 tables (9 schemas). Not connected to
any real banking system or real customer data.

## Start / stop

```
cd database/docker
docker compose up -d      # start
docker compose down       # stop (data persists in the core_bank_data volume)
docker compose down -v    # stop and wipe all data
```

## Connect

Credentials are in `database/docker/.env` (gitignored — do not commit it).

```
psql -h localhost -p 55432 -U core_bank_admin -d core_bank
```

Or from any Postgres client / BI tool / ORM: `postgresql://core_bank_admin:<password>@localhost:55432/core_bank`

## Rebuild from scratch

```
cd database/docker && docker compose down -v && docker compose up -d
# wait for the container to report healthy, then:
psql -h localhost -p 55432 -U core_bank_admin -d core_bank -f ../migrations/001_initial_schema.sql
psql -h localhost -p 55432 -U core_bank_admin -d core_bank -f ../migrations/002_credit_management_extensions.sql
python ../seeders/generate_data.py
```

Migrations in `database/migrations/` are applied in filename order; each new one is additive (numbered, never edited in place).

`generate_data.py` is seeded (SEED=42) — reruns against an empty schema reproduce the
same dataset. It takes about 35 seconds and prints a row-count summary plus a GL
balance check when done.

## What's in it

An India-only domestic retail bank, single currency (INR): 1,500 customers (individuals
+ a few entities) across 14 branches in major Indian cities, Aadhaar/PAN/passport KYC
documents, ~2,000 accounts, ~134,000 transactions with a fully balanced double-entry
ledger (~268,000 journal lines), ~507 loans (personal/home/auto/education/SME) with
amortization schedules and a realistic delinquent/written-off tail, PEP and
sanctions-screening records, devices/login sessions, complaints, notifications, and
more (~576,000 rows total) — see the published schema design doc for the full
table-by-table rationale.

Multi-currency/cross-border fields (`master.exchange_rates`, foreign-currency
accounts) exist in the schema but are intentionally left unpopulated for now — this
run is scoped to a single country and currency. Extending to NRI/cross-border data is
a matter of re-running the generator with that scope widened, not a schema change.

This is a **source-of-truth** database only: it stores operational records, never a
computed credit/fraud/AML/risk score. Those are meant to be computed by external
software reading this database — see the "What this database deliberately does not
store" section of the design doc.
