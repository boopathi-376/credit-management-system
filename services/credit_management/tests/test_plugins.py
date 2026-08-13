"""Plugin-level tests against the real (rolled-back) database — each
product's rule engine, decision thresholds, and cross-field validation.
"""
from app.core_engine.enums import DecisionOutcome
from app.core_engine.workflow_engine import route


def test_personal_loan_declines_on_failed_rule_regardless_of_foir(db_session):
    # Requested amount far beyond 120x income — must DECLINE even though
    # a human wouldn't expect FOIR to even be the deciding factor here.
    result = route(
        "PERSONAL_LOAN",
        {"requested_amount": 50_000_000, "requested_tenure_months": 60, "credit_score": 900},
        customer_id=1, db=db_session,
    )
    assert result.is_valid
    assert result.decision == DecisionOutcome.DECLINE
    assert any(not r.passed for r in result.rule_results)


def test_personal_loan_invalid_schema_never_reaches_rules(db_session):
    result = route(
        "PERSONAL_LOAN", {"requested_amount": -1, "requested_tenure_months": 36, "credit_score": 700},
        customer_id=1, db=db_session,
    )
    assert not result.is_valid
    assert result.decision is None
    assert result.rule_results == []


def test_unknown_customer_is_reported_not_raised(db_session):
    result = route(
        "PERSONAL_LOAN", {"requested_amount": 10_000, "requested_tenure_months": 12, "credit_score": 700},
        customer_id=999_999_999, db=db_session,
    )
    assert not result.is_valid
    assert "999999999" in result.validation_errors[0].message


def test_home_loan_ltv_over_ceiling_declines_with_explanation(db_session):
    result = route(
        "HOME_LOAN",
        {
            "requested_amount": 2_900_000, "requested_tenure_months": 180, "credit_score": 760,
            "property_value": 3_000_000, "property_address": "Test Address", "title_verified": True,
        },
        customer_id=1, db=db_session,
    )
    assert result.decision == DecisionOutcome.DECLINE
    failed = {r.rule_name for r in result.failed_rules()}
    assert "maximum_ltv" in failed


def test_home_loan_amount_over_property_value_is_invalid_not_declined(db_session):
    # Structurally impossible (LTV > 100%) — caught at validation, before rules ever run.
    result = route(
        "HOME_LOAN",
        {
            "requested_amount": 3_500_000, "requested_tenure_months": 180, "credit_score": 760,
            "property_value": 3_000_000, "property_address": "Test Address", "title_verified": True,
        },
        customer_id=1, db=db_session,
    )
    assert not result.is_valid
    assert result.rule_results == []


def test_vehicle_loan_rejects_vehicle_older_than_ceiling(db_session):
    result = route(
        "VEHICLE_LOAN",
        {
            "requested_amount": 100_000, "requested_tenure_months": 24, "credit_score": 720,
            "vehicle_make": "Test", "vehicle_model": "Old", "vehicle_value": 150_000,
            "vehicle_age_years": 9.0, "dealer_reference": "DLR-TEST",
        },
        customer_id=1, db=db_session,
    )
    assert result.decision == DecisionOutcome.DECLINE
    assert any(r.rule_name == "maximum_vehicle_age" and not r.passed for r in result.rule_results)


def test_education_loan_is_qualified_on_co_applicant_not_applicant(db_session):
    # customer_id=1 is ~36 years old — fails the student age rule — but
    # nothing about their own income/employment is ever checked.
    result = route(
        "EDUCATION_LOAN",
        {
            "requested_amount": 600_000, "requested_tenure_months": 84,
            "institution_name": "Test University", "institution_recognized": True,
            "course_name": "M.Tech", "course_duration_months": 24, "admission_confirmed": True,
            "moratorium_months": 24,
            "co_applicant_name": "Parent", "co_applicant_monthly_income": 80_000,
            "co_applicant_credit_score": 780, "co_applicant_existing_monthly_debt": 5_000,
        },
        customer_id=1, db=db_session,
    )
    failed_names = {r.rule_name for r in result.failed_rules()}
    assert "applicant_age_within_bounds" in failed_names
    assert not any("income" in name and "co_applicant" not in name for name in {r.rule_name for r in result.rule_results})


def test_education_loan_moratorium_shorter_than_course_is_invalid(db_session):
    result = route(
        "EDUCATION_LOAN",
        {
            "requested_amount": 600_000, "requested_tenure_months": 84,
            "institution_name": "Test University", "institution_recognized": True,
            "course_name": "M.Tech", "course_duration_months": 24, "admission_confirmed": True,
            "moratorium_months": 12,
            "co_applicant_name": "Parent", "co_applicant_monthly_income": 80_000,
            "co_applicant_credit_score": 780, "co_applicant_existing_monthly_debt": 5_000,
        },
        customer_id=1, db=db_session,
    )
    assert not result.is_valid


def test_pricing_only_computed_when_all_rules_pass(db_session):
    # A DECLINE from a failed rule must never carry a priced offer.
    result = route(
        "VEHICLE_LOAN",
        {
            "requested_amount": 100_000, "requested_tenure_months": 24, "credit_score": 720,
            "vehicle_make": "Test", "vehicle_model": "Old", "vehicle_value": 150_000,
            "vehicle_age_years": 9.0, "dealer_reference": "DLR-TEST",
        },
        customer_id=1, db=db_session,
    )
    assert result.decision == DecisionOutcome.DECLINE
    assert result.pricing is None
