"""Loans API — disburse, status, repayment schedule, record payment,
foreclosure. Offer accept/decline lives here too since it's the step
immediately before disbursement.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.core_engine.exceptions import CreditEngineError, InsufficientFundsOrFrozenAccount, InvalidStateTransition
from app.repositories.application_repository import ApplicationRepository
from app.repositories.loan_repository import LoanRepository
from app.repositories.offer_repository import OfferRepository
from app.schemas.application import OfferActionRequest, OfferResponse
from app.schemas.loan import (
    DisbursementRequest,
    ForeclosureRequest,
    LoanResponse,
    PaymentResponse,
    RecordPaymentRequest,
    RepaymentScheduleEntryResponse,
)
from app.services.disbursement_service import DisbursementService
from app.services.offer_service import OfferService
from app.services.payment_service import PaymentService

router = APIRouter(tags=["loans"])


@router.get("/applications/{application_number}/offer", response_model=OfferResponse)
def get_offer(application_number: str, db: Session = Depends(get_db)):
    application = ApplicationRepository(db).get_by_number(application_number)
    if application is None:
        raise HTTPException(status_code=404, detail=f"No application {application_number!r}")
    offers = OfferRepository(db)
    offer = offers.get_active_for_application(application.application_id) or offers.get_accepted_for_application(
        application.application_id
    )
    if offer is None:
        raise HTTPException(status_code=404, detail=f"No offer for application {application_number!r}")
    return offer


@router.post("/applications/{application_number}/offer/accept", response_model=OfferResponse)
def accept_offer(application_number: str, body: OfferActionRequest, db: Session = Depends(get_db)):
    try:
        return OfferService(db).accept(application_number=application_number, actor=body.actor)
    except CreditEngineError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/applications/{application_number}/offer/decline", response_model=OfferResponse)
def decline_offer(application_number: str, body: OfferActionRequest, db: Session = Depends(get_db)):
    try:
        return OfferService(db).decline(application_number=application_number, actor=body.actor)
    except CreditEngineError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/applications/{application_number}/disburse", response_model=LoanResponse)
def disburse_loan(application_number: str, body: DisbursementRequest, db: Session = Depends(get_db)):
    try:
        return DisbursementService(db).disburse(
            application_number=application_number, disbursement_account_id=body.disbursement_account_id,
            channel_code=body.channel_code, actor=body.actor,
        )
    except InvalidStateTransition as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except InsufficientFundsOrFrozenAccount as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except CreditEngineError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/loans/{loan_account_number}", response_model=LoanResponse)
def get_loan_status(loan_account_number: str, db: Session = Depends(get_db)):
    loan = LoanRepository(db).get_by_account_number(loan_account_number)
    if loan is None:
        raise HTTPException(status_code=404, detail=f"No loan {loan_account_number!r}")
    return loan


@router.get("/loans/{loan_account_number}/schedule", response_model=list[RepaymentScheduleEntryResponse])
def get_repayment_schedule(loan_account_number: str, db: Session = Depends(get_db)):
    loan = LoanRepository(db).get_by_account_number(loan_account_number)
    if loan is None:
        raise HTTPException(status_code=404, detail=f"No loan {loan_account_number!r}")
    return loan.repayment_schedule


@router.post("/loans/{loan_account_number}/payments", response_model=PaymentResponse, status_code=201)
def record_payment(loan_account_number: str, body: RecordPaymentRequest, db: Session = Depends(get_db)):
    loan = LoanRepository(db).get_by_account_number(loan_account_number)
    if loan is None:
        raise HTTPException(status_code=404, detail=f"No loan {loan_account_number!r}")
    try:
        return PaymentService(db).record_payment(
            loan_id=loan.loan_id, amount=body.amount, payment_mode=body.payment_mode,
            channel_code=body.channel_code, reference=body.reference, actor=body.actor,
        )
    except CreditEngineError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/loans/{loan_account_number}/foreclose", response_model=LoanResponse)
def foreclose_loan(loan_account_number: str, body: ForeclosureRequest, db: Session = Depends(get_db)):
    loan = LoanRepository(db).get_by_account_number(loan_account_number)
    if loan is None:
        raise HTTPException(status_code=404, detail=f"No loan {loan_account_number!r}")
    try:
        return PaymentService(db).request_foreclosure(
            loan_id=loan.loan_id, channel_code=body.channel_code, reference=body.reference, actor=body.actor,
        )
    except CreditEngineError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
