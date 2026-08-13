# Credit Management System - Software Design Specification (Claude Code Edition)

> **Purpose**
>
> This document is a coding specification intended for Claude Code or
> another AI coding agent. It is derived from the supplied architecture
> report but rewritten as an implementation blueprint. It intentionally
> removes references to existing repositories, folders and source files.
> The implementation must follow this specification rather than invent
> architecture.

------------------------------------------------------------------------

# 1. Goals

Build an enterprise Credit Management System supporting multiple lending
products using a plugin architecture.

Supported products:

-   Personal Loan
-   Home Loan
-   Vehicle Loan
-   Education Loan

The system must provide:

-   Conversational application intake
-   Deterministic credit decisioning
-   Human review
-   Pricing
-   Offer generation
-   Loan servicing
-   Audit logging

LLMs are optional assistants and never influence credit decisions.

------------------------------------------------------------------------

# 2. High-Level Architecture

``` text
API / Chat

↓

Workflow Router

↓

Plugin Registry

↓

Product Plugin

↓

Validation

↓

Rule Engine

↓

Financial Engine

↓

Decision Engine

↓

Pricing

↓

Offer

↓

Persistence
```

The router never contains product logic.

------------------------------------------------------------------------

# 3. Plugin Contract

Every plugin exposes:

-   product_code
-   process(application)

Each plugin owns its own:

-   Schema
-   Validation
-   Rules
-   Financial calculations
-   Decision logic
-   Pricing
-   Offer generation

------------------------------------------------------------------------

# 4. Execution Pipeline

Each submission executes exactly these stages.

1.  Schema Validation
2.  Cross-field Validation
3.  Rule Evaluation
4.  Financial Calculation
5.  Decision
6.  Explanation
7.  Human Review
8.  Final Approval
9.  Pricing
10. Offer

No stage may be skipped except Pricing and Offer when not approved.

------------------------------------------------------------------------

# 5. Decision Rules

Decision order is fixed.

1.  Any failed eligibility rule → DECLINE
2.  Otherwise:
    -   FOIR ≤ Auto Threshold → APPROVE
    -   FOIR ≤ Refer Threshold → REFER
    -   Else DECLINE

Business decisions must remain deterministic.

------------------------------------------------------------------------

# 6. Product Specifications

## Personal Loan

Eligibility

-   Age 21--60
-   Monthly income ≥ 15000
-   Credit score ≥ 650
-   Employment ≥ 1 year (salaried)
-   Requested amount ≤ 120 × monthly income

Indicative Rate

14%

Pricing

-   ≥800 → 11.5%
-   ≥750 → 13%
-   ≥700 → 14.5%
-   ≥650 → 16.5%

FOIR

-   ≤50% Approve
-   ≤65% Refer

------------------------------------------------------------------------

## Home Loan

Eligibility

-   Age 21--65
-   Income ≥25000
-   Credit score ≥700
-   LTV ≤80%
-   Verified property title

Indicative Rate

9%

Pricing based on LTV.

------------------------------------------------------------------------

## Vehicle Loan

Eligibility

-   Age 21--60
-   Income ≥18000
-   Credit score ≥650
-   Vehicle age ≤8 years
-   LTV ≤85%

Indicative Rate

11%

------------------------------------------------------------------------

## Education Loan

Eligibility based on co-applicant.

-   Student age 17--30
-   Co-applicant income ≥20000
-   Co-applicant score ≥650
-   Recognized institution
-   Admission confirmed

Indicative Rate

10%

------------------------------------------------------------------------

# 7. Conversation Engine

Conversation builds a complete application before submission.

Phases

1.  Product discovery
2.  Slot filling
3.  Confirmation
4.  Submission

Requirements

-   Resume interrupted sessions
-   Multi-field extraction
-   Corrections
-   Confirmation before submission
-   Validation while collecting

------------------------------------------------------------------------

# 8. State Machines

Application

NEW

↓

VALIDATION

↓

APPROVE / REFER / DECLINE

↓

FINAL_APPROVED

↓

DISBURSED

Terminal

-   FINAL_DECLINED
-   WITHDRAWN
-   EXPIRED
-   DISBURSED

Loan

ACTIVE

↓

OVERDUE

↓

NON_PERFORMING

↓

CLOSED

------------------------------------------------------------------------

# 9. Repository Layer

Repositories

-   CustomerRepository
-   ApplicationRepository
-   LoanRepository
-   ReviewRepository
-   OfferRepository
-   PaymentRepository
-   AuditRepository

Repositories contain persistence only.

------------------------------------------------------------------------

# 10. Service Layer

Services

-   WorkflowService
-   ValidationService
-   DecisionService
-   PricingService
-   OfferService
-   HumanReviewService
-   ConversationService

------------------------------------------------------------------------

# 11. APIs

Applications

-   Create
-   Submit
-   Update
-   Withdraw
-   Review

Loans

-   Disburse
-   Status
-   Repayment schedule
-   Record payment
-   Foreclosure

Products

-   List products
-   Product rules

Utility

-   EMI calculation

------------------------------------------------------------------------

# 12. LLM Integration

Allowed

-   Product discovery
-   Intent extraction
-   Slot extraction
-   Explanation generation
-   Recommendation
-   Conversational assistance

Forbidden

-   Credit decision
-   Rule evaluation
-   FOIR calculation
-   DTI calculation
-   Pricing
-   Approval
-   Database writes

LLM failures must never stop the workflow.

------------------------------------------------------------------------

# 13. Non-functional Requirements

-   Deterministic decisions
-   Full audit trail
-   Idempotent operations
-   Thread safety
-   Plugin extensibility
-   Configurable policies
-   Structured logging
-   Unit and integration tests

------------------------------------------------------------------------

# 14. Deliverables

Claude should implement:

-   FastAPI backend
-   PostgreSQL integration
-   SQLAlchemy ORM
-   Pydantic models
-   Plugin framework
-   Conversation engine
-   Workflow engine
-   Four loan plugins
-   Repository layer
-   REST APIs
-   Audit logging
-   Human review
-   Tests

No architectural decisions should be invented outside this
specification.
