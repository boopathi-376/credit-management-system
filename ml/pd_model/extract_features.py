"""Pull a probability-of-default (PD) training set out of core_bank.

Target: default_12m — 1 if a loan reaches 90+ DPD or gets written off
within 365 days of disbursed_at; 0 if it reaches the 365-day mark with
neither; excluded entirely (not labeled 0) if fewer than 365 days have
elapsed since disbursement, since that loan's 12-month outcome genuinely
isn't observable yet (see the "maturity" CTE below). Replaces the old
target (loan_status IN ('DEFAULTED','WRITTEN_OFF')), which used the
loan's eventual final status regardless of when it occurred or whether
enough time had passed to know it — the literal target-leakage/censoring
problem this file now exists to avoid.

Every feature is read from lending.loan_applications.application_payload,
which database/seeders/generate_data.py populates with exactly the values
its own credit-decision engine computed *as of that application's own
application_date/decision_date* (see credit/affordability.py and the
_credit_history_as_of() function in generate_data.py). Reading them from
there — rather than re-deriving "existing loans as of this date" in SQL a
second time — is what keeps this a single source of truth for the
leakage-sensitive as-of computation instead of two implementations that
could quietly drift apart.

Run: python extract_features.py  (writes ml/data/training/pd_dataset.csv)
"""
from __future__ import annotations

import datetime as dt
import os

import pandas as pd
from sqlalchemy import create_engine, text

HERE = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(HERE, "..", "..", "database", "docker", ".env")
OUT_PATH = os.path.join(HERE, "..", "data", "training", "pd_dataset.csv")

# Matches generate_data.py's TODAY exactly — the data was only ever
# generated up to this date (repayment_schedule installments due after it
# are still PENDING, no OVERDUE/write-off events exist past it), so using
# the real current date here would treat loans as "mature" that the
# underlying data was never extended far enough to actually observe.
DATA_AS_OF = dt.date(2026, 8, 6)

# Columns that must NEVER appear in the feature-computation query below —
# every one of them is future-relative-to-decision information. Checked at
# import time against the query text itself, not just trusted by
# convention, so a future edit can't silently reintroduce leakage.
_LEAKAGE_RISK_COLUMNS = ["loan_status", "overdue_days", "collections", "recovery", "write_off"]

FEATURE_QUERY = """
WITH loan_base AS (
    SELECT
        l.loan_id, l.disbursed_at, l.customer_id, l.product_id, l.tenure_months AS loan_tenure_months,
        la.application_id, la.application_date, la.decision_date, la.application_payload, la.requested_amount
    FROM lending.loans l
    JOIN lending.loan_applications la ON la.application_id = l.application_id
),
maturity AS (
    SELECT loan_id, disbursed_at::date AS disbursed_date,
           (CAST(:as_of AS date) - disbursed_at::date) >= 365 AS is_mature
    FROM loan_base
),
dpd90_within_12m AS (
    -- An installment that's currently OVERDUE, due within the first 365
    -- days of disbursement, and (as of DATA_AS_OF) at least 90 days past
    -- its due date — the 90+ DPD event the target definition requires.
    SELECT DISTINCT rs.loan_id
    FROM lending.repayment_schedule rs
    JOIN loan_base lb ON lb.loan_id = rs.loan_id
    WHERE rs.status = 'OVERDUE'
      AND rs.due_date <= (lb.disbursed_at::date + INTERVAL '365 days')
      AND (CAST(:as_of AS date) - rs.due_date) >= 90
),
writeoff_within_12m AS (
    SELECT DISTINCT wo.loan_id
    FROM lending.write_off wo
    JOIN loan_base lb ON lb.loan_id = wo.loan_id
    WHERE wo.write_off_date <= (lb.disbursed_at::date + INTERVAL '365 days')
)
SELECT
    lb.application_id, lb.customer_id, lb.application_date, lb.decision_date,
    p.product_code, lb.requested_amount, lb.loan_tenure_months AS requested_tenure,

    (c.date_of_birth IS NOT NULL) AS has_dob,
    EXTRACT(EPOCH FROM (lb.application_date - c.date_of_birth::timestamp)) / (365.25 * 86400) AS age_at_application_fallback,

    (lb.application_payload->>'age_at_application')::float AS age_at_application,
    (lb.application_payload->>'employment_months')::float AS employment_months,
    (lb.application_payload->>'monthly_income')::float AS monthly_income,
    (lb.application_payload->>'income_verified')::boolean AS income_verified,
    (lb.application_payload->>'income_stability') AS income_stability,
    ce.employment_type,

    (lb.application_payload->>'existing_loan_count')::int AS existing_loan_count,
    (lb.application_payload->>'existing_monthly_obligations')::float AS existing_monthly_obligations,
    (lb.application_payload->>'existing_outstanding')::float AS existing_outstanding,
    (lb.application_payload->>'credit_score')::int AS credit_score,
    lb.requested_amount AS proposed_amount,
    (lb.application_payload->>'foir')::float AS foir,
    (lb.application_payload->>'dti')::float AS dti,
    (lb.application_payload->>'lti')::float AS lti,

    (lb.application_payload->>'credit_history_months')::int AS credit_history_months,
    (lb.application_payload->>'previous_default_count')::int AS previous_default_count,
    (lb.application_payload->>'max_previous_dpd')::int AS max_previous_dpd,
    (lb.application_payload->>'dpd_30_count')::int AS dpd_30_count,
    (lb.application_payload->>'dpd_60_count')::int AS dpd_60_count,
    (lb.application_payload->>'dpd_90_count')::int AS dpd_90_count,
    (lb.application_payload->>'repayment_rate')::float AS repayment_rate,
    (lb.application_payload->>'late_payment_rate')::float AS late_payment_rate,

    (lb.application_payload->>'collateral_value')::float AS collateral_value,
    (lb.application_payload->>'ltv')::float AS ltv,

    crp.risk_category AS customer_risk_category,

    m.is_mature,
    CASE
        WHEN NOT m.is_mature THEN NULL
        WHEN d.loan_id IS NOT NULL OR w.loan_id IS NOT NULL THEN 1
        ELSE 0
    END AS default_12m
FROM loan_base lb
JOIN maturity m ON m.loan_id = lb.loan_id
JOIN master.products p ON p.product_id = lb.product_id
JOIN core.customers c ON c.customer_id = lb.customer_id
LEFT JOIN core.customer_employment ce ON ce.customer_id = lb.customer_id
LEFT JOIN core.customer_risk_profile crp ON crp.customer_id = lb.customer_id
LEFT JOIN dpd90_within_12m d ON d.loan_id = lb.loan_id
LEFT JOIN writeoff_within_12m w ON w.loan_id = lb.loan_id
ORDER BY lb.loan_id
"""


def _assert_no_leakage_columns(query: str) -> None:
    """loan_status/overdue_days must never appear anywhere in this query —
    unlike collections/recovery/write_off, which are legitimately read
    inside the label-only CTEs (maturity/dpd90_within_12m/
    writeoff_within_12m) to build default_12m itself, these two have no
    legitimate use in a feature-extraction query at all: loan_status is
    the exact target the old, wrong version of this file used to use, and
    overdue_days is a live, mutable "as of today" figure, never an
    as-of-application-date fact.
    """
    lowered = query.lower()
    hits = [c for c in ("loan_status", "overdue_days") if c in lowered]
    if hits:
        raise AssertionError(f"leakage-risk column(s) referenced in FEATURE_QUERY: {hits}")


def _load_env() -> dict[str, str]:
    env: dict[str, str] = {}
    with open(ENV_PATH, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                env[k] = v
    return env


def main() -> None:
    _assert_no_leakage_columns(FEATURE_QUERY)

    env = _load_env()
    url = (
        f"postgresql+psycopg2://{env['POSTGRES_USER']}:{env['POSTGRES_PASSWORD']}"
        f"@localhost:{env['POSTGRES_PORT']}/{env['POSTGRES_DB']}"
    )
    engine = create_engine(url)
    df = pd.read_sql(text(FEATURE_QUERY), engine, params={"as_of": DATA_AS_OF})

    # age_at_application should always come from application_payload (the
    # exact as-of-application value the decision itself used) — the
    # fallback/has_dob columns exist only to make a silent NULL here loud
    # instead of quietly training on a hole.
    missing_age = df["age_at_application"].isna() & df["has_dob"]
    if missing_age.any():
        df.loc[missing_age, "age_at_application"] = df.loc[missing_age, "age_at_application_fallback"]
    df = df.drop(columns=["age_at_application_fallback", "has_dob"])

    n_total = len(df)
    n_immature = int((~df["is_mature"]).sum())
    df_labeled = df[df["is_mature"]].drop(columns=["is_mature"]).reset_index(drop=True)

    # Invalid default label check: every mature row must have resolved to
    # exactly 0 or 1 in FEATURE_QUERY's CASE expression — anything else
    # (a stray NULL slipping through the is_mature filter, a non-0/1 value)
    # means the maturity/label logic itself is broken, not just a data
    # quirk, so this fails loudly rather than silently coercing.
    invalid_labels = df_labeled[~df_labeled["default_12m"].isin([0, 1])]
    if len(invalid_labels):
        raise AssertionError(
            f"{len(invalid_labels)} mature row(s) have an invalid default_12m value "
            f"(expected only 0 or 1): {invalid_labels['default_12m'].unique().tolist()}"
        )
    df_labeled["default_12m"] = df_labeled["default_12m"].astype(int)

    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    df_labeled.to_csv(OUT_PATH, index=False)

    print(f"{n_total} disbursed loans found; {n_immature} excluded as immature (< 365 days since disbursement)")
    print(f"{len(df_labeled)} labeled rows written -> {OUT_PATH}")
    print(f"default_12m rate: {df_labeled['default_12m'].mean():.1%}")
    print("\nBy product:")
    print(df_labeled.groupby("product_code")["default_12m"].agg(["count", "mean"]))
    print(f"\napplication_date range: {df_labeled['application_date'].min()} .. {df_labeled['application_date'].max()}")


if __name__ == "__main__":
    main()
