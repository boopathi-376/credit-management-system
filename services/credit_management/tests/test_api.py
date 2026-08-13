"""End-to-end API tests through FastAPI's TestClient — the same code path
a real caller (chat tool, HTTP client, batch job) would go through.
"""


def test_health_check(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_list_products(client):
    resp = client.get("/products")
    assert resp.status_code == 200
    codes = {p["product_code"] for p in resp.json()}
    assert codes == {"PERSONAL_LOAN", "HOME_LOAN", "AUTO_LOAN", "EDUCATION_LOAN"}


def test_get_product_rules_reads_live_constants(client):
    resp = client.get("/products/PERSONAL_LOAN/rules")
    assert resp.status_code == 200
    body = resp.json()
    assert body["eligibility_constants"]["MIN_CREDIT_SCORE"] == 650
    assert body["decision_thresholds"]["AUTO_APPROVE_MAX_FOIR"] == 0.50
    assert "requested_amount" in body["input_schema"]["properties"]


def test_unknown_product_rules_returns_404(client):
    resp = client.get("/products/CREDIT_CARD/rules")
    assert resp.status_code == 404


def test_emi_utility_endpoint(client):
    resp = client.post("/utils/emi", json={"principal": 100000, "annual_rate_pct": 12.0, "tenure_months": 12})
    assert resp.status_code == 200
    assert resp.json()["emi"] == 8884.88


def test_submit_application_declines_cleanly(client):
    resp = client.post(
        "/applications",
        json={
            "customer_id": 1, "product_code": "PERSONAL_LOAN",
            "application": {
                "requested_amount": 50_000_000, "requested_tenure_months": 60, "credit_score": 900,
            },
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["application"]["status"] == "FINAL_DECLINED"
    assert body["decision"] == "DECLINE"
    assert any(not r["passed"] for r in body["rule_results"])


def test_submit_application_invalid_input_returns_field_errors(client):
    resp = client.post(
        "/applications",
        json={"customer_id": 1, "product_code": "PERSONAL_LOAN", "application": {"requested_amount": -1}},
    )
    assert resp.status_code == 201  # a rejected application is still a successfully-processed request
    body = resp.json()
    assert body["application"]["status"] == "REJECTED_INVALID_INPUT"
    assert not body["is_valid"]
    assert len(body["validation_errors"]) > 0


def test_submit_unknown_product_returns_404(client):
    resp = client.post(
        "/applications", json={"customer_id": 1, "product_code": "CREDIT_CARD", "application": {}}
    )
    assert resp.status_code == 404


def test_get_application_status_not_found(client):
    resp = client.get("/applications/APP-9999999")
    assert resp.status_code == 404


def test_full_lifecycle_through_the_api(client):
    submit = client.post(
        "/applications",
        json={
            "customer_id": 1, "product_code": "PERSONAL_LOAN",
            "application": {
                "requested_amount": 6000, "requested_tenure_months": 6, "credit_score": 850,
                "other_monthly_obligations": 0,
            },
        },
    )
    assert submit.status_code == 201
    app_number = submit.json()["application"]["application_number"]
    status = submit.json()["application"]["status"]

    if status == "PENDING_REVIEW":
        review = client.post(
            f"/applications/{app_number}/review",
            json={"approved": True, "reviewer_id": 1, "comments": "ok"},
        )
        assert review.status_code == 200
        assert review.json()["status"] == "FINAL_APPROVED"

    accept = client.post(f"/applications/{app_number}/offer/accept", json={})
    assert accept.status_code == 200
    assert accept.json()["status"] == "ACCEPTED"

    disburse = client.post(
        f"/applications/{app_number}/disburse", json={"disbursement_account_id": 1, "channel_code": "BRANCH"}
    )
    assert disburse.status_code == 200
    loan_number = disburse.json()["loan_account_number"]
    assert disburse.json()["outstanding_principal"] == 6000.0

    schedule = client.get(f"/loans/{loan_number}/schedule")
    assert schedule.status_code == 200
    assert len(schedule.json()) == 6

    first_due = schedule.json()[0]["total_due"]
    payment = client.post(
        f"/loans/{loan_number}/payments",
        json={
            "amount": first_due, "payment_mode": "TRANSFER", "channel_code": "ONLINE",
            "reference": f"API-TEST-{loan_number}",
        },
    )
    assert payment.status_code == 201

    foreclose = client.post(f"/loans/{loan_number}/foreclose", json={"reference": f"API-FORECLOSE-{loan_number}"})
    assert foreclose.status_code == 200
    assert foreclose.json()["loan_status"] == "CLOSED"
    assert foreclose.json()["outstanding_principal"] == 0.0


def test_record_payment_rejects_non_positive_amount(client):
    resp = client.post(
        "/loans/LN-0000001/payments",
        json={"amount": 0, "payment_mode": "TRANSFER", "channel_code": "ONLINE", "reference": "BAD-AMOUNT-1"},
    )
    assert resp.status_code == 422

    resp = client.post(
        "/loans/LN-0000001/payments",
        json={"amount": -500, "payment_mode": "TRANSFER", "channel_code": "ONLINE", "reference": "BAD-AMOUNT-2"},
    )
    assert resp.status_code == 422


def test_withdraw_requires_matching_customer_number(client):
    # Same deterministic terms as test_full_lifecycle_through_the_api — known
    # to reach a withdrawable state (FINAL_APPROVED) for CUS-0000001, unlike
    # a DECLINE/REJECTED outcome, which the state machine never allows
    # WITHDRAWN from.
    submit = client.post(
        "/applications",
        json={
            "customer_id": 1, "product_code": "PERSONAL_LOAN",
            "application": {
                "requested_amount": 6_000, "requested_tenure_months": 6, "credit_score": 850,
                "other_monthly_obligations": 0,
            },
        },
    )
    app_number = submit.json()["application"]["application_number"]
    if submit.json()["application"]["status"] == "PENDING_REVIEW":
        client.post(f"/applications/{app_number}/review", json={"approved": True, "reviewer_id": 1, "comments": "ok"})

    wrong_customer = client.post(f"/applications/{app_number}/withdraw?customer_number=CUS-0000002")
    assert wrong_customer.status_code == 403

    unknown_customer = client.post(f"/applications/{app_number}/withdraw?customer_number=CUS-9999999")
    assert unknown_customer.status_code == 403

    correct_customer = client.post(f"/applications/{app_number}/withdraw?customer_number=CUS-0000001")
    assert correct_customer.status_code == 200
    assert correct_customer.json()["status"] == "WITHDRAWN"
