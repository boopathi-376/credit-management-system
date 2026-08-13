"""Customer profile and reviewer-queue APIs — read-only aggregation views
that exist to make the frontend usable in one round trip each, rather than
the UI stitching several calls together itself.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.models.master import Product
from app.repositories.application_repository import ApplicationRepository
from app.repositories.customer_repository import CustomerRepository
from app.repositories.loan_repository import LoanRepository
from app.repositories.review_repository import ReviewRepository
from app.schemas.customer import CustomerProfileResponse, ReviewQueueItemResponse

router = APIRouter(tags=["customers"])


@router.get("/customers/{customer_number}", response_model=CustomerProfileResponse)
def get_customer_profile(customer_number: str, db: Session = Depends(get_db)):
    customer = CustomerRepository(db).get_by_customer_number(customer_number)
    if customer is None:
        raise HTTPException(status_code=404, detail=f"No customer {customer_number!r}")

    current_employment = customer.current_employment()
    return CustomerProfileResponse(
        customer_id=customer.customer_id,
        customer_number=customer.customer_number,
        full_legal_name=customer.full_legal_name,
        customer_type=customer.customer_type,
        customer_status=customer.customer_status,
        accounts=customer.accounts,
        applications=ApplicationRepository(db).list_by_customer(customer.customer_id),
        loans=LoanRepository(db).list_by_customer(customer.customer_id),
        employment_type=current_employment.employment_type if current_employment else None,
        verified_monthly_income=customer.verified_monthly_income() or None,
    )


@router.get("/reviews/pending", response_model=list[ReviewQueueItemResponse])
def list_pending_reviews(db: Session = Depends(get_db)):
    reviews = ReviewRepository(db).list_pending()
    customers = CustomerRepository(db)
    items: list[ReviewQueueItemResponse] = []
    for review in reviews:
        application = review.application
        product = db.get(Product, application.product_id)
        customer = customers.get_by_id(application.customer_id)
        items.append(
            ReviewQueueItemResponse(
                review_id=review.review_id,
                application_number=application.application_number,
                customer_number=customer.customer_number,
                customer_name=customer.full_legal_name,
                product_code=product.product_code if product else "UNKNOWN",
                requested_amount=application.requested_amount,
                reason=review.reason,
                created_at=review.created_at,
            )
        )
    return items
