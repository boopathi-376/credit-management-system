"""Applications API — create/submit, status, withdraw, review.

Every handler here does the same three things and nothing else: parse the
request, call exactly one service method, map the result to a response
model. All the actual behavior lives in app.services — this file is
intentionally thin.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import Settings, get_db, get_settings
from app.core_engine.exceptions import CreditEngineError
from app.models.lending import LoanApplication
from app.models.master import Product
from app.repositories.application_repository import ApplicationRepository
from app.repositories.customer_repository import CustomerRepository
from app.schemas.application import (
    ApplicationResponse,
    ReviewDecisionRequest,
    SubmissionResultResponse,
    SubmitApplicationRequest,
)
from app.services.human_review_service import HumanReviewService
from app.services.workflow_service import WorkflowService

router = APIRouter(prefix="/applications", tags=["applications"])


def _enrich(application: LoanApplication, db: Session) -> ApplicationResponse:
    customer = CustomerRepository(db).get_by_id(application.customer_id)
    product = db.get(Product, application.product_id)
    response = ApplicationResponse.model_validate(application)
    response.customer_number = customer.customer_number if customer else None
    response.product_code = product.product_code if product else None
    response.loan_account_number = application.loan.loan_account_number if application.loan else None
    return response


@router.post("", response_model=SubmissionResultResponse, status_code=201)
def submit_application(
    body: SubmitApplicationRequest, db: Session = Depends(get_db), settings: Settings = Depends(get_settings)
):
    service = WorkflowService(
        db, application_expiry_days=settings.application_expiry_days, offer_validity_days=settings.offer_validity_days
    )
    try:
        outcome = service.submit_application(
            customer_id=body.customer_id, product_code=body.product_code,
            raw_application=body.application, actor=body.actor,
        )
    except CreditEngineError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    result = outcome.result
    return SubmissionResultResponse(
        application=_enrich(outcome.application, db),
        is_valid=result.is_valid,
        validation_errors=[e.model_dump() for e in result.validation_errors],
        decision=result.decision.value if result.decision else None,
        rule_results=[r.model_dump() for r in result.rule_results],
        financial=result.financial.model_dump() if result.financial else None,
        rationale=result.rationale,
    )


@router.get("/{application_number}", response_model=ApplicationResponse)
def get_application_status(application_number: str, db: Session = Depends(get_db)):
    application = ApplicationRepository(db).get_by_number(application_number)
    if application is None:
        raise HTTPException(status_code=404, detail=f"No application {application_number!r}")
    return _enrich(application, db)


@router.post("/{application_number}/withdraw", response_model=ApplicationResponse)
def withdraw_application(
    application_number: str, customer_number: str, actor: str = "CUSTOMER", db: Session = Depends(get_db)
):
    """`customer_number` must belong to the customer who owns this
    application — closes the gap where any caller who knew or guessed an
    application number could withdraw it with no proof of ownership at
    all. This is a knowledge-based check, not real authentication (there
    is no login upstream of this API anywhere in the service, by design —
    see app/chat/session_store.py's identical caveat for the chat layer);
    it stops the free-for-all the finding described without inventing an
    auth system that's out of scope here.
    """
    application = ApplicationRepository(db).get_by_number(application_number)
    if application is None:
        raise HTTPException(status_code=404, detail=f"No application {application_number!r}")

    customer = CustomerRepository(db).get_by_customer_number(customer_number)
    if customer is None or customer.customer_id != application.customer_id:
        raise HTTPException(
            status_code=403, detail="customer_number does not match the owner of this application."
        )

    settings = get_settings()
    service = WorkflowService(
        db, application_expiry_days=settings.application_expiry_days, offer_validity_days=settings.offer_validity_days
    )
    try:
        application = service.withdraw_application(application_number=application_number, actor=actor)
    except CreditEngineError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _enrich(application, db)


@router.post("/{application_number}/review", response_model=ApplicationResponse)
def review_pending_application(application_number: str, body: ReviewDecisionRequest, db: Session = Depends(get_db)):
    service = HumanReviewService(db)
    try:
        application = service.resolve(
            application_number=application_number, approved=body.approved, reviewer_id=body.reviewer_id,
            comments=body.comments, actor=body.actor,
        )
    except CreditEngineError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _enrich(application, db)
