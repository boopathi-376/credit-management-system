"""Products API — list products (from master.products) and expose each
product's rules, read live from the plugin's own modules.

Per the architecture report: this endpoint is metadata only, never an
eligibility engine. It reads the same constants rules.py/decision.py
actually enforce — never a separately maintained copy of those numbers.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.core_engine.calculations import calculate_emi
from app.core_engine.enums import ProductCode
from app.core_engine.exceptions import UnknownProductCode
from app.plugins.education_loan import decision as education_decision
from app.plugins.education_loan import rules as education_rules
from app.plugins.education_loan.schema import EducationLoanApplicationInput
from app.plugins.home_loan import decision as home_decision
from app.plugins.home_loan import rules as home_rules
from app.plugins.home_loan.schema import HomeLoanApplicationInput
from app.plugins.personal_loan import decision as personal_decision
from app.plugins.personal_loan import rules as personal_rules
from app.plugins.personal_loan.schema import PersonalLoanApplicationInput
from app.plugins.vehicle_loan import decision as vehicle_decision
from app.plugins.vehicle_loan import rules as vehicle_rules
from app.plugins.vehicle_loan.schema import VehicleLoanApplicationInput
from app.repositories.product_repository import ProductRepository
from app.schemas.product import (
    EmiCalculationRequest,
    EmiCalculationResponse,
    ProductRulesResponse,
    ProductSummaryResponse,
)

router = APIRouter(tags=["products"])

# (input schema, rules module, decision module) — the only place this
# mapping exists; get_product_rules() below reads everything from here.
_PRODUCT_MODULES = {
    ProductCode.PERSONAL_LOAN: (PersonalLoanApplicationInput, personal_rules, personal_decision),
    ProductCode.HOME_LOAN: (HomeLoanApplicationInput, home_rules, home_decision),
    ProductCode.VEHICLE_LOAN: (VehicleLoanApplicationInput, vehicle_rules, vehicle_decision),
    ProductCode.EDUCATION_LOAN: (EducationLoanApplicationInput, education_rules, education_decision),
}


def _module_constants(module) -> dict[str, float | int]:
    return {name: value for name, value in vars(module).items() if name.isupper() and isinstance(value, (int, float))}


@router.get("/products", response_model=list[ProductSummaryResponse])
def list_products(db: Session = Depends(get_db)):
    products = ProductRepository(db)
    return [
        products.get_by_code(plugin_code.value if plugin_code != ProductCode.VEHICLE_LOAN else "AUTO_LOAN")
        for plugin_code in _PRODUCT_MODULES
    ]


@router.get("/products/{product_code}/rules", response_model=ProductRulesResponse)
def get_product_rules(product_code: str):
    try:
        code = ProductCode(product_code)
    except ValueError as exc:
        raise UnknownProductCode(product_code) from exc
    if code not in _PRODUCT_MODULES:
        raise HTTPException(status_code=404, detail=f"No plugin registered for {product_code!r}")

    schema_cls, rules_module, decision_module = _PRODUCT_MODULES[code]
    return ProductRulesResponse(
        product_code=code.value,
        input_schema=schema_cls.model_json_schema(),
        eligibility_constants=_module_constants(rules_module),
        decision_thresholds=_module_constants(decision_module),
    )


@router.post("/utils/emi", response_model=EmiCalculationResponse)
def compute_emi(body: EmiCalculationRequest):
    return EmiCalculationResponse(emi=calculate_emi(body.principal, body.annual_rate_pct, body.tenure_months))
