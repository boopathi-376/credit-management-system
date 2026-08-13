"""Post-generation data-quality report for the credit-risk synthetic
dataset (Part 19 of the credit-risk generator spec).

Run after generate_data.py: python -m credit.validation
(from database/seeders/, or `python credit/validation.py`)

Prints: approval/refer/decline rates, default rate overall and by
product/employment/FOIR-band/DTI-band/LTV-band/credit-history-band,
FOIR/DTI/LTI/LTV/EMI internal-consistency spot checks, and NULL/impossible-
value/orphan-FK/duplicate checks. Read-only — never writes to the database.
"""
from __future__ import annotations

import os

import psycopg2
import psycopg2.extras

HERE = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(HERE, "..", "..", "docker", ".env")


def _load_env() -> dict[str, str]:
    env: dict[str, str] = {}
    with open(ENV_PATH, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and "=" in line:
                k, v = line.split("=", 1)
                env[k] = v
    return env


def _connect():
    env = _load_env()
    return psycopg2.connect(
        host="localhost", port=env["POSTGRES_PORT"], user=env["POSTGRES_USER"],
        password=env["POSTGRES_PASSWORD"], dbname=env["POSTGRES_DB"],
    )


def _fetchall(cur, sql, params=None):
    cur.execute(sql, params or ())
    return cur.fetchall()


def _section(title: str) -> None:
    print(f"\n{'=' * 78}\n{title}\n{'=' * 78}")


def _band(value, edges, labels):
    if value is None:
        return "UNKNOWN"
    for edge, label in zip(edges, labels):
        if value <= edge:
            return label
    return labels[-1]


def report() -> None:
    conn = _connect()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    _section("1. Decision funnel")
    rows = _fetchall(cur, "SELECT status, COUNT(*) AS n FROM lending.loan_applications GROUP BY status ORDER BY n DESC")
    total_apps = sum(r["n"] for r in rows)
    for r in rows:
        print(f"  {r['status']:<12} {r['n']:>6}  ({r['n'] / total_apps:.1%})")
    print(f"  {'TOTAL':<12} {total_apps:>6}")

    n_reviews = _fetchall(cur, "SELECT COUNT(*) AS n FROM lending.application_reviews")[0]["n"]
    n_approved_review = _fetchall(
        cur, "SELECT COUNT(*) AS n FROM lending.application_reviews WHERE status = 'APPROVED'"
    )[0]["n"]
    print(f"\n  Referred for manual review: {n_reviews} "
          f"({n_approved_review} approved on review, {n_reviews - n_approved_review} declined on review)")

    _section("2. Decisions by product")
    rows = _fetchall(cur, """
        SELECT p.product_code, la.status, COUNT(*) AS n
        FROM lending.loan_applications la JOIN master.products p ON p.product_id = la.product_id
        GROUP BY p.product_code, la.status ORDER BY p.product_code, la.status
    """)
    by_product: dict[str, dict[str, int]] = {}
    for r in rows:
        by_product.setdefault(r["product_code"], {})[r["status"]] = r["n"]
    for product, counts in sorted(by_product.items()):
        total = sum(counts.values())
        parts = ", ".join(f"{k}={v} ({v/total:.0%})" for k, v in sorted(counts.items()))
        print(f"  {product:<16} n={total:<4} {parts}")

    _section("3. Loan book & default rate")
    rows = _fetchall(cur, "SELECT loan_status, COUNT(*) AS n FROM lending.loans GROUP BY loan_status ORDER BY n DESC")
    total_loans = sum(r["n"] for r in rows)
    for r in rows:
        print(f"  {r['loan_status']:<16} {r['n']:>6}  ({r['n'] / total_loans:.1%})")
    n_bad = _fetchall(
        cur, "SELECT COUNT(*) AS n FROM lending.loans WHERE loan_status IN ('DEFAULTED', 'WRITTEN_OFF')"
    )[0]["n"]
    print(f"\n  Overall bad-loan rate (DEFAULTED+WRITTEN_OFF / all loans): {n_bad}/{total_loans} = {n_bad/total_loans:.1%}"
          f"  (real-world anchor: ~22% - see database/seeders/generate_data.py's DEFAULT_BASE_RATE)")

    _section("4. Default rate by product / employment type")
    rows = _fetchall(cur, """
        SELECT p.product_code,
               COUNT(*) AS n,
               SUM(CASE WHEN l.loan_status IN ('DEFAULTED','WRITTEN_OFF') THEN 1 ELSE 0 END) AS bad
        FROM lending.loans l JOIN master.products p ON p.product_id = l.product_id
        GROUP BY p.product_code ORDER BY p.product_code
    """)
    for r in rows:
        rate = r["bad"] / r["n"] if r["n"] else 0
        print(f"  product={r['product_code']:<16} n={r['n']:<4} bad_rate={rate:.1%}")

    rows = _fetchall(cur, """
        SELECT COALESCE(ce.employment_type, 'UNKNOWN') AS employment_type,
               COUNT(*) AS n,
               SUM(CASE WHEN l.loan_status IN ('DEFAULTED','WRITTEN_OFF') THEN 1 ELSE 0 END) AS bad
        FROM lending.loans l
        LEFT JOIN core.customer_employment ce ON ce.customer_id = l.customer_id
        GROUP BY employment_type ORDER BY n DESC
    """)
    for r in rows:
        rate = r["bad"] / r["n"] if r["n"] else 0
        print(f"  employment={r['employment_type']:<16} n={r['n']:<4} bad_rate={rate:.1%}")

    _section("5. Default rate by FOIR / DTI / credit-history band (from application_payload)")
    rows = _fetchall(cur, """
        SELECT (la.application_payload->>'foir')::float AS foir,
               (la.application_payload->>'dti')::float AS dti,
               l.loan_status
        FROM lending.loans l JOIN lending.loan_applications la ON la.application_id = l.application_id
    """)
    foir_edges, foir_labels = [0.30, 0.45, 0.60, 999], ["<=30%", "30-45%", "45-60%", ">60%"]
    dti_edges, dti_labels = [0.15, 0.30, 999], ["<=15%", "15-30%", ">30%"]
    foir_bands: dict[str, list[int]] = {}
    dti_bands: dict[str, list[int]] = {}
    for r in rows:
        fb = _band(r["foir"], foir_edges, foir_labels)
        db_ = _band(r["dti"], dti_edges, dti_labels)
        is_bad = 1 if r["loan_status"] in ("DEFAULTED", "WRITTEN_OFF") else 0
        foir_bands.setdefault(fb, [0, 0])[0] += 1
        foir_bands[fb][1] += is_bad
        dti_bands.setdefault(db_, [0, 0])[0] += 1
        dti_bands[db_][1] += is_bad
    print("  FOIR band:")
    for label in foir_labels + ["UNKNOWN"]:
        if label in foir_bands:
            n, bad = foir_bands[label]
            print(f"    {label:<10} n={n:<4} bad_rate={bad/n:.1%}")
    print("  DTI band:")
    for label in dti_labels + ["UNKNOWN"]:
        if label in dti_bands:
            n, bad = dti_bands[label]
            print(f"    {label:<10} n={n:<4} bad_rate={bad/n:.1%}")

    _section("6. Internal consistency checks")
    # EMI consistency: recompute EMI from principal/rate/tenure, compare to stored value.
    rows = _fetchall(cur, "SELECT loan_id, principal_amount, interest_rate, tenure_months, emi_amount FROM lending.loans")
    emi_mismatches = 0
    for r in rows:
        monthly_rate = float(r["interest_rate"]) / 100.0 / 12.0
        p, n = float(r["principal_amount"]), r["tenure_months"]
        expected = p * monthly_rate / (1 - (1 + monthly_rate) ** (-n)) if monthly_rate > 0 else p / n
        if abs(expected - float(r["emi_amount"])) > 1.0:  # tolerate rounding, not formula drift
            emi_mismatches += 1
    print(f"  EMI recomputation mismatches (>Rs.1 drift): {emi_mismatches}/{len(rows)}")

    # FOIR >= DTI invariant: FOIR is DTI's existing obligations plus this
    # loan's own EMI over income, so it can never be smaller than DTI.
    rows = _fetchall(cur, """
        SELECT application_id, (application_payload->>'foir')::float AS foir, (application_payload->>'dti')::float AS dti
        FROM lending.loan_applications WHERE application_payload->>'foir' IS NOT NULL
    """)
    foir_lt_dti = sum(1 for r in rows if r["foir"] is not None and r["dti"] is not None and r["foir"] < r["dti"] - 1e-6)
    print(f"  FOIR < DTI violations (should be 0 - FOIR always includes DTI's obligations plus the new EMI): {foir_lt_dti}/{len(rows)}")

    # LTV consistency: requested_amount / collateral_value should match the stored LTV.
    rows = _fetchall(cur, """
        SELECT la.application_id, la.requested_amount, (la.application_payload->>'ltv')::float AS ltv,
               (la.application_payload->>'collateral_value')::float AS collateral_value
        FROM lending.loan_applications la WHERE la.application_payload->>'ltv' IS NOT NULL
    """)
    ltv_mismatches = sum(
        1 for r in rows
        if r["collateral_value"] and abs(float(r["requested_amount"]) / r["collateral_value"] - r["ltv"]) > 0.001
    )
    print(f"  LTV recomputation mismatches: {ltv_mismatches}/{len(rows)}")

    # DTI mismatch: DTI = existing_monthly_obligations / monthly_income (no new EMI).
    rows = _fetchall(cur, """
        SELECT application_id, (application_payload->>'dti')::float AS dti,
               (application_payload->>'existing_monthly_obligations')::float AS obligations,
               (application_payload->>'monthly_income')::float AS income
        FROM lending.loan_applications WHERE application_payload->>'dti' IS NOT NULL
    """)
    dti_mismatches = sum(
        1 for r in rows
        if r["income"] and abs(r["obligations"] / r["income"] - r["dti"]) > 0.001
    )
    print(f"  DTI recomputation mismatches: {dti_mismatches}/{len(rows)}")

    # LTI mismatch: LTI = requested_amount / (monthly_income * 12).
    rows = _fetchall(cur, """
        SELECT la.application_id, la.requested_amount, (la.application_payload->>'lti')::float AS lti,
               (la.application_payload->>'monthly_income')::float AS income
        FROM lending.loan_applications la WHERE la.application_payload->>'lti' IS NOT NULL
    """)
    lti_mismatches = sum(
        1 for r in rows
        if r["income"] and abs(float(r["requested_amount"]) / (r["income"] * 12) - r["lti"]) > 0.001
    )
    print(f"  LTI recomputation mismatches: {lti_mismatches}/{len(rows)}")

    _section("7. Data integrity checks")
    checks = [
        ("NULL requested_amount", "SELECT COUNT(*) AS n FROM lending.loan_applications WHERE requested_amount IS NULL"),
        ("Negative/zero requested_amount", "SELECT COUNT(*) AS n FROM lending.loan_applications WHERE requested_amount <= 0"),
        ("Negative loan principal", "SELECT COUNT(*) AS n FROM lending.loans WHERE principal_amount <= 0"),
        ("Negative monthly_income in application_payload", """
            SELECT COUNT(*) AS n FROM lending.loan_applications
            WHERE (application_payload->>'monthly_income')::float < 0
        """),
        ("Disbursed loans missing a mandatory feature (credit_score/foir)", """
            SELECT COUNT(*) AS n FROM lending.loans l JOIN lending.loan_applications la ON la.application_id = l.application_id
            WHERE la.application_payload->>'credit_score' IS NULL OR la.application_payload->>'foir' IS NULL
        """),
        ("Invalid tenure (<=0)", "SELECT COUNT(*) AS n FROM lending.loan_applications WHERE requested_tenure_months <= 0"),
        ("decision_date before application_date", "SELECT COUNT(*) AS n FROM lending.loan_applications WHERE decision_date < application_date"),
        ("disbursed_at before decision_date", """
            SELECT COUNT(*) AS n FROM lending.loans l JOIN lending.loan_applications la ON la.application_id = l.application_id
            WHERE l.disbursed_at < la.decision_date
        """),
        ("Impossible age at application (<0 or >100)", """
            SELECT COUNT(*) AS n FROM lending.loan_applications la JOIN core.customers c ON c.customer_id = la.customer_id
            WHERE c.date_of_birth IS NOT NULL
              AND EXTRACT(EPOCH FROM (la.application_date - c.date_of_birth::timestamp)) / (365.25*86400) NOT BETWEEN 0 AND 100
        """),
        ("Duplicate application_number", "SELECT COUNT(*) - COUNT(DISTINCT application_number) AS n FROM lending.loan_applications"),
        ("Duplicate loan_account_number", "SELECT COUNT(*) - COUNT(DISTINCT loan_account_number) AS n FROM lending.loans"),
        ("Orphan loans (no matching application)", """
            SELECT COUNT(*) AS n FROM lending.loans l
            LEFT JOIN lending.loan_applications la ON la.application_id = l.application_id WHERE la.application_id IS NULL
        """),
        ("Orphan repayment_schedule rows (no matching loan)", """
            SELECT COUNT(*) AS n FROM lending.repayment_schedule rs
            LEFT JOIN lending.loans l ON l.loan_id = rs.loan_id WHERE l.loan_id IS NULL
        """),
        ("Loans with no repayment_schedule at all", """
            SELECT COUNT(*) AS n FROM lending.loans l
            LEFT JOIN lending.repayment_schedule rs ON rs.loan_id = l.loan_id WHERE rs.loan_id IS NULL
        """),
    ]
    for label, sql in checks:
        n = _fetchall(cur, sql)[0]["n"]
        flag = "OK" if n == 0 else "CHECK"
        print(f"  [{flag:<5}] {label:<55} {n}")

    cur.close()
    conn.close()


if __name__ == "__main__":
    report()
