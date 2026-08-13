-- ============================================================================
-- Credit Management System — schema extensions
--
-- Adds the two tables the credit management application needs that don't
-- already exist: a human-review record (application review queue) and a
-- generated loan offer record. Also widens loan_applications.status to fit
-- the full application state machine's status names, and adds the columns
-- the workflow needs to track submitted input and lifecycle timestamps.
--
-- Consistent with the source-of-truth discipline the rest of this schema
-- follows: this migration stores facts (what was submitted, what was
-- decided, when) — never a computed FOIR/DTI/LTV value. Those are computed
-- by the application at request time and, when they need to be part of an
-- audit trail, are logged into audit.audit_logs as part of the decision
-- event JSON, not persisted as first-class columns here.
-- ============================================================================

ALTER TABLE lending.loan_applications
  ALTER COLUMN status TYPE VARCHAR(30),
  ADD COLUMN IF NOT EXISTS application_payload JSONB,
  ADD COLUMN IF NOT EXISTS withdrawn_at TIMESTAMP,
  ADD COLUMN IF NOT EXISTS expires_at TIMESTAMP,
  ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP NOT NULL DEFAULT now();

ALTER TABLE lending.loans
  ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP NOT NULL DEFAULT now();

CREATE TABLE lending.application_reviews (
  review_id          BIGSERIAL PRIMARY KEY,
  application_id     BIGINT NOT NULL REFERENCES lending.loan_applications(application_id),
  assigned_to        BIGINT REFERENCES core.employees(employee_id),
  reason             TEXT,                                  -- why the application was referred (e.g. FOIR band)
  status             VARCHAR(15) NOT NULL DEFAULT 'PENDING', -- PENDING / APPROVED / DECLINED
  reviewer_comments  TEXT,
  resolved_by        BIGINT REFERENCES core.employees(employee_id),
  resolved_at        TIMESTAMP,
  created_at         TIMESTAMP NOT NULL DEFAULT now()
);
CREATE INDEX idx_review_application ON lending.application_reviews(application_id);
CREATE INDEX idx_review_status ON lending.application_reviews(status);

CREATE TABLE lending.loan_offers (
  offer_id         BIGSERIAL PRIMARY KEY,
  application_id   BIGINT NOT NULL REFERENCES lending.loan_applications(application_id),
  offered_amount   NUMERIC(14,2) NOT NULL,
  interest_rate    NUMERIC(6,4) NOT NULL,
  tenure_months    INTEGER NOT NULL,
  emi_amount       NUMERIC(14,2) NOT NULL,
  processing_fee   NUMERIC(14,2) NOT NULL DEFAULT 0,
  other_terms      JSONB,                                   -- product-specific terms, e.g. moratorium_months, collateral_required
  status           VARCHAR(15) NOT NULL DEFAULT 'ACTIVE',    -- ACTIVE / ACCEPTED / DECLINED / EXPIRED
  created_at       TIMESTAMP NOT NULL DEFAULT now(),
  expires_at       TIMESTAMP NOT NULL,
  accepted_at      TIMESTAMP
);
CREATE INDEX idx_offer_application ON lending.loan_offers(application_id);
