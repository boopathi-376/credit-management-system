-- ============================================================================
-- Core Banking Data Platform — Schema of Record
-- 9 schemas, 48 tables. Source of truth only: operational records, never a
-- computed credit/fraud/AML/risk/forecast value. See design doc for rationale.
--
-- Load order: schemas -> tables (no FKs) -> foreign keys -> indexes -> triggers.
-- Tables are created without inline FK constraints first so table order never
-- has to match dependency order; all FKs are added afterward via ALTER TABLE.
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS core;
CREATE SCHEMA IF NOT EXISTS master;
CREATE SCHEMA IF NOT EXISTS payments;
CREATE SCHEMA IF NOT EXISTS deposits;
CREATE SCHEMA IF NOT EXISTS lending;
CREATE SCHEMA IF NOT EXISTS general_ledger;
CREATE SCHEMA IF NOT EXISTS security;
CREATE SCHEMA IF NOT EXISTS audit;
CREATE SCHEMA IF NOT EXISTS notification;

-- ============================================================================
-- TABLES — master
-- ============================================================================

CREATE TABLE master.currencies (
  currency_code  CHAR(3) PRIMARY KEY,
  currency_name  TEXT NOT NULL,
  minor_unit     SMALLINT NOT NULL,
  is_active      BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE master.countries (
  country_code               CHAR(3) PRIMARY KEY,
  country_name                TEXT NOT NULL,
  region                        VARCHAR(30),
  is_high_risk_jurisdiction       BOOLEAN NOT NULL DEFAULT FALSE,
  currency_code                     CHAR(3)
);

CREATE TABLE master.holiday_calendar (
  holiday_id       BIGSERIAL PRIMARY KEY,
  country_code     CHAR(3),
  holiday_date     DATE NOT NULL,
  holiday_name     TEXT,
  is_bank_holiday  BOOLEAN NOT NULL DEFAULT TRUE,
  UNIQUE(country_code, holiday_date)
);

CREATE TABLE master.exchange_rates (
  rate_id         BIGSERIAL PRIMARY KEY,
  base_currency   CHAR(3) NOT NULL,
  quote_currency  CHAR(3) NOT NULL,
  rate_date       DATE NOT NULL,
  rate            NUMERIC(18,8) NOT NULL,
  UNIQUE(base_currency, quote_currency, rate_date)
);

CREATE TABLE master.interest_rate_index (
  index_id        BIGSERIAL PRIMARY KEY,
  index_name      TEXT NOT NULL,
  effective_date  DATE NOT NULL,
  rate_value      NUMERIC(7,4) NOT NULL,
  UNIQUE(index_name, effective_date)
);

CREATE TABLE master.products (
  product_id           BIGSERIAL PRIMARY KEY,
  product_code         VARCHAR(30) UNIQUE NOT NULL,
  product_name         TEXT NOT NULL,
  product_category     VARCHAR(20) NOT NULL,
  currency_code        CHAR(3),
  interest_rate_type   VARCHAR(10),
  base_interest_rate   NUMERIC(6,4),
  min_balance          NUMERIC(14,2) DEFAULT 0,
  is_active            BOOLEAN NOT NULL DEFAULT TRUE,
  effective_from       DATE,
  effective_to         DATE
);

CREATE TABLE master.sanctions_watchlist (
  watchlist_entry_id  BIGSERIAL PRIMARY KEY,
  list_source         TEXT NOT NULL,
  entity_name         TEXT NOT NULL,
  entity_type         VARCHAR(15),
  date_of_birth       DATE,
  nationality         CHAR(3),
  listed_at           DATE,
  is_active           BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE master.economic_indicators (
  indicator_id       BIGSERIAL PRIMARY KEY,
  indicator_type     VARCHAR(30) NOT NULL,
  observation_date   DATE NOT NULL,
  region_or_country  CHAR(3),
  value              NUMERIC(18,4) NOT NULL,
  unit               VARCHAR(15),
  UNIQUE(indicator_type, observation_date, region_or_country)
);

-- ============================================================================
-- TABLES — core
-- ============================================================================

CREATE TABLE core.branches (
  branch_id      BIGSERIAL PRIMARY KEY,
  branch_code    VARCHAR(10) UNIQUE NOT NULL,
  branch_name    TEXT NOT NULL,
  country_code   CHAR(3),
  city           TEXT,
  state          TEXT,
  opened_date    DATE,
  branch_status  VARCHAR(15) NOT NULL DEFAULT 'ACTIVE'
);

CREATE TABLE core.atms (
  atm_id                BIGSERIAL PRIMARY KEY,
  atm_code              VARCHAR(10) UNIQUE NOT NULL,
  branch_id             BIGINT NOT NULL,
  location_description  TEXT,
  atm_type              VARCHAR(15),
  installed_date        DATE,
  atm_status            VARCHAR(15) NOT NULL DEFAULT 'ACTIVE'
);

CREATE TABLE core.employees (
  employee_id       BIGSERIAL PRIMARY KEY,
  employee_number   VARCHAR(15) UNIQUE NOT NULL,
  branch_id         BIGINT,
  full_name         TEXT NOT NULL,
  designation       TEXT,
  department        VARCHAR(30),
  employment_status VARCHAR(15) NOT NULL DEFAULT 'ACTIVE',
  hired_at          DATE
);

CREATE TABLE core.customers (
  customer_id        BIGSERIAL PRIMARY KEY,
  customer_number    VARCHAR(20) UNIQUE NOT NULL,
  customer_type      VARCHAR(15) NOT NULL,
  full_legal_name    TEXT NOT NULL,
  date_of_birth      DATE,
  incorporation_date DATE,
  nationality        CHAR(3),
  gender             VARCHAR(10),
  marital_status     VARCHAR(15),
  customer_status    VARCHAR(15) NOT NULL DEFAULT 'ACTIVE',
  onboarding_branch_id BIGINT,
  onboarded_at       TIMESTAMP NOT NULL DEFAULT now(),
  updated_at         TIMESTAMP NOT NULL DEFAULT now(),
  CONSTRAINT chk_customer_type CHECK (
    (customer_type = 'INDIVIDUAL' AND date_of_birth IS NOT NULL) OR
    (customer_type = 'ENTITY' AND incorporation_date IS NOT NULL)
  )
);

CREATE TABLE core.customer_addresses (
  address_id     BIGSERIAL PRIMARY KEY,
  customer_id    BIGINT NOT NULL,
  address_type   VARCHAR(15) NOT NULL,
  line1          TEXT NOT NULL,
  line2          TEXT,
  city           TEXT,
  state          TEXT,
  postal_code    VARCHAR(15),
  country_code   CHAR(3),
  is_primary     BOOLEAN NOT NULL DEFAULT FALSE,
  valid_from     DATE NOT NULL DEFAULT current_date,
  valid_to       DATE
);

CREATE TABLE core.customer_contacts (
  contact_id     BIGSERIAL PRIMARY KEY,
  customer_id    BIGINT NOT NULL,
  contact_type   VARCHAR(15) NOT NULL,
  contact_value  TEXT NOT NULL,
  is_verified    BOOLEAN NOT NULL DEFAULT FALSE,
  is_primary     BOOLEAN NOT NULL DEFAULT FALSE,
  created_at     TIMESTAMP NOT NULL DEFAULT now()
);

CREATE TABLE core.customer_employment (
  employment_id          BIGSERIAL PRIMARY KEY,
  customer_id            BIGINT NOT NULL,
  employer_name          TEXT,
  occupation             TEXT,
  employment_type        VARCHAR(20),
  employer_sector        VARCHAR(30),
  employment_start_date  DATE,
  employment_end_date    DATE
);

CREATE TABLE core.customer_income (
  income_id             BIGSERIAL PRIMARY KEY,
  customer_id           BIGINT NOT NULL,
  income_type           VARCHAR(20) NOT NULL,
  declared_amount       NUMERIC(14,2) NOT NULL,
  currency_code         CHAR(3) NOT NULL,
  frequency             VARCHAR(15) NOT NULL,
  declared_at           DATE NOT NULL,
  verification_status   VARCHAR(15) NOT NULL DEFAULT 'UNVERIFIED',
  verification_source   TEXT
);

CREATE TABLE core.customer_documents (
  document_id        BIGSERIAL PRIMARY KEY,
  customer_id        BIGINT NOT NULL,
  document_type      VARCHAR(30) NOT NULL,
  document_number    TEXT,
  issuing_country    CHAR(3),
  issue_date         DATE,
  expiry_date        DATE,
  storage_reference  TEXT,
  verified_at        TIMESTAMP,
  verified_by        BIGINT
);

CREATE TABLE core.customer_kyc (
  kyc_id              BIGSERIAL PRIMARY KEY,
  customer_id         BIGINT NOT NULL,
  kyc_level           VARCHAR(15) NOT NULL,
  kyc_status          VARCHAR(15) NOT NULL DEFAULT 'PENDING',
  is_pep              BOOLEAN NOT NULL DEFAULT FALSE,
  pep_category        VARCHAR(30),
  source_of_funds     TEXT,
  source_of_wealth    TEXT,
  kyc_completed_at    TIMESTAMP,
  next_review_due     DATE NOT NULL,
  reviewed_by         BIGINT
);

CREATE TABLE core.customer_risk_profile (
  risk_profile_id      BIGSERIAL PRIMARY KEY,
  customer_id          BIGINT NOT NULL,
  risk_category        VARCHAR(10) NOT NULL,
  classification_basis TEXT,
  assigned_by          BIGINT NOT NULL,
  assigned_at          TIMESTAMP NOT NULL DEFAULT now(),
  next_review_date     DATE NOT NULL
);

CREATE TABLE core.accounts (
  account_id        BIGSERIAL PRIMARY KEY,
  account_number    VARCHAR(20) UNIQUE NOT NULL,
  customer_id       BIGINT NOT NULL,
  product_id        BIGINT NOT NULL,
  branch_id         BIGINT,
  currency_code     CHAR(3) NOT NULL,
  account_status    VARCHAR(15) NOT NULL DEFAULT 'ACTIVE',
  ledger_balance    NUMERIC(18,2) NOT NULL DEFAULT 0,
  available_balance NUMERIC(18,2) NOT NULL DEFAULT 0,
  hold_amount       NUMERIC(18,2) NOT NULL DEFAULT 0,
  opened_at         TIMESTAMP NOT NULL DEFAULT now(),
  closed_at         TIMESTAMP
);

CREATE TABLE core.beneficiaries (
  beneficiary_id             BIGSERIAL PRIMARY KEY,
  customer_id                BIGINT NOT NULL,
  beneficiary_name           TEXT NOT NULL,
  beneficiary_account_number TEXT,
  beneficiary_bank_name      TEXT,
  beneficiary_bank_country   CHAR(3),
  relationship               VARCHAR(30),
  registered_at              TIMESTAMP NOT NULL DEFAULT now(),
  is_active                  BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE core.cards (
  card_id             BIGSERIAL PRIMARY KEY,
  card_number_masked  VARCHAR(25) NOT NULL,
  account_id          BIGINT NOT NULL,
  card_type           VARCHAR(15),
  card_network        VARCHAR(20),
  issued_at           DATE,
  expiry_date         DATE,
  card_status         VARCHAR(15) NOT NULL DEFAULT 'ACTIVE'
);

CREATE TABLE core.complaints (
  complaint_id           BIGSERIAL PRIMARY KEY,
  customer_id            BIGINT NOT NULL,
  account_id             BIGINT,
  related_transaction_id BIGINT,
  category               VARCHAR(30),
  description            TEXT,
  status                 VARCHAR(15) NOT NULL DEFAULT 'OPEN',
  raised_at              TIMESTAMP NOT NULL DEFAULT now(),
  resolved_at            TIMESTAMP,
  handled_by             BIGINT
);

-- ============================================================================
-- TABLES — security (created before payments: transactions references devices)
-- ============================================================================

CREATE TABLE security.registered_devices (
  device_id           BIGSERIAL PRIMARY KEY,
  customer_id         BIGINT NOT NULL,
  device_fingerprint  TEXT NOT NULL,
  device_type         VARCHAR(15),
  os_name             TEXT,
  first_seen_at       TIMESTAMP NOT NULL DEFAULT now(),
  last_seen_at        TIMESTAMP,
  is_trusted          BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE security.login_sessions (
  session_id    BIGSERIAL PRIMARY KEY,
  customer_id   BIGINT NOT NULL,
  device_id     BIGINT,
  login_at      TIMESTAMP NOT NULL DEFAULT now(),
  logout_at     TIMESTAMP,
  ip_address    INET,
  channel_code  VARCHAR(15),
  login_status  VARCHAR(15)
);

CREATE TABLE security.security_actions (
  action_id      BIGSERIAL PRIMARY KEY,
  customer_id    BIGINT NOT NULL,
  account_id     BIGINT,
  card_id        BIGINT,
  action_type    VARCHAR(20) NOT NULL,
  reason         TEXT,
  performed_by   BIGINT,
  performed_at   TIMESTAMP NOT NULL DEFAULT now()
);

CREATE TABLE security.watchlist_screenings (
  screening_id        BIGSERIAL PRIMARY KEY,
  customer_id         BIGINT NOT NULL,
  watchlist_entry_id  BIGINT,
  screened_at         TIMESTAMP NOT NULL DEFAULT now(),
  match_found         BOOLEAN NOT NULL DEFAULT FALSE,
  disposition         VARCHAR(20),
  reviewed_by         BIGINT,
  reviewed_at         TIMESTAMP
);

-- ============================================================================
-- TABLES — payments
-- ============================================================================

CREATE TABLE payments.transaction_types (
  transaction_type_code  VARCHAR(20) PRIMARY KEY,
  description            TEXT,
  direction              VARCHAR(10)
);

CREATE TABLE payments.channels (
  channel_code  VARCHAR(15) PRIMARY KEY,
  description   TEXT
);

CREATE TABLE payments.transactions (
  transaction_id             BIGSERIAL PRIMARY KEY,
  txn_reference              VARCHAR(30) UNIQUE NOT NULL,
  account_id                 BIGINT NOT NULL,
  counterparty_account_id    BIGINT,
  beneficiary_id             BIGINT,
  card_id                    BIGINT,
  atm_id                     BIGINT,
  branch_id                  BIGINT,
  device_id                  BIGINT,
  transaction_type_code      VARCHAR(20) NOT NULL,
  channel_code               VARCHAR(15) NOT NULL,
  amount                     NUMERIC(18,2) NOT NULL CHECK (amount > 0),
  currency_code              CHAR(3) NOT NULL,
  value_date                 DATE NOT NULL,
  posted_at                  TIMESTAMP NOT NULL DEFAULT now(),
  txn_status                 VARCHAR(15) NOT NULL DEFAULT 'POSTED',
  reversal_of_transaction_id BIGINT
);

CREATE TABLE payments.standing_instructions (
  instruction_id  BIGSERIAL PRIMARY KEY,
  account_id      BIGINT NOT NULL,
  beneficiary_id  BIGINT,
  amount          NUMERIC(14,2),
  frequency       VARCHAR(15),
  next_run_date   DATE,
  status          VARCHAR(15) NOT NULL DEFAULT 'ACTIVE'
);

-- ============================================================================
-- TABLES — deposits
-- ============================================================================

CREATE TABLE deposits.term_deposits (
  term_deposit_id      BIGSERIAL PRIMARY KEY,
  account_id           BIGINT NOT NULL UNIQUE,
  principal_amount     NUMERIC(18,2) NOT NULL,
  interest_rate        NUMERIC(6,4) NOT NULL,
  tenure_months        INTEGER NOT NULL,
  start_date           DATE NOT NULL,
  maturity_date        DATE NOT NULL,
  maturity_instruction VARCHAR(20),
  status               VARCHAR(15) NOT NULL DEFAULT 'ACTIVE'
);

CREATE TABLE deposits.deposit_interest_postings (
  posting_id       BIGSERIAL PRIMARY KEY,
  term_deposit_id  BIGINT,
  account_id       BIGINT NOT NULL,
  posting_date     DATE NOT NULL,
  interest_amount  NUMERIC(14,2) NOT NULL,
  transaction_id   BIGINT
);

-- ============================================================================
-- TABLES — lending
-- ============================================================================

CREATE TABLE lending.loan_applications (
  application_id          BIGSERIAL PRIMARY KEY,
  application_number      VARCHAR(20) UNIQUE NOT NULL,
  customer_id             BIGINT NOT NULL,
  product_id              BIGINT NOT NULL,
  requested_amount        NUMERIC(14,2) NOT NULL,
  requested_tenure_months INTEGER,
  application_date        TIMESTAMP NOT NULL DEFAULT now(),
  status                  VARCHAR(15) NOT NULL DEFAULT 'SUBMITTED',
  decision_date           TIMESTAMP,
  decision_by             BIGINT,
  rejection_reason        TEXT
);

CREATE TABLE lending.loans (
  loan_id                  BIGSERIAL PRIMARY KEY,
  loan_account_number      VARCHAR(20) UNIQUE NOT NULL,
  application_id           BIGINT,
  customer_id              BIGINT NOT NULL,
  disbursement_account_id  BIGINT,
  product_id               BIGINT NOT NULL,
  principal_amount         NUMERIC(14,2) NOT NULL,
  interest_rate            NUMERIC(6,4) NOT NULL,
  tenure_months            INTEGER NOT NULL,
  emi_amount               NUMERIC(14,2),
  outstanding_principal    NUMERIC(14,2) NOT NULL,
  disbursed_at             TIMESTAMP,
  maturity_date            DATE,
  loan_status              VARCHAR(15) NOT NULL DEFAULT 'ACTIVE',
  overdue_days             INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE lending.loan_guarantors (
  guarantor_id          BIGSERIAL PRIMARY KEY,
  loan_id                BIGINT NOT NULL,
  guarantor_customer_id  BIGINT NOT NULL,
  guarantee_amount       NUMERIC(14,2),
  consent_date           DATE
);

CREATE TABLE lending.collateral (
  collateral_id    BIGSERIAL PRIMARY KEY,
  loan_id          BIGINT NOT NULL,
  collateral_type  VARCHAR(20),
  description      TEXT,
  declared_value   NUMERIC(14,2),
  valuation_date   DATE,
  valuer_reference TEXT
);

CREATE TABLE lending.repayment_schedule (
  schedule_id     BIGSERIAL PRIMARY KEY,
  loan_id         BIGINT NOT NULL,
  installment_no  INTEGER NOT NULL,
  due_date        DATE NOT NULL,
  principal_due   NUMERIC(14,2),
  interest_due    NUMERIC(14,2),
  total_due       NUMERIC(14,2),
  status          VARCHAR(15) NOT NULL DEFAULT 'PENDING',
  UNIQUE(loan_id, installment_no)
);

CREATE TABLE lending.loan_payments (
  payment_id      BIGSERIAL PRIMARY KEY,
  loan_id         BIGINT NOT NULL,
  schedule_id     BIGINT,
  transaction_id  BIGINT,
  payment_date    TIMESTAMP NOT NULL,
  amount_paid     NUMERIC(14,2) NOT NULL,
  payment_mode    VARCHAR(15)
);

CREATE TABLE lending.collections (
  collection_case_id  BIGSERIAL PRIMARY KEY,
  loan_id             BIGINT NOT NULL,
  opened_at           TIMESTAMP NOT NULL DEFAULT now(),
  assigned_to         BIGINT,
  delinquency_bucket  VARCHAR(15),
  status              VARCHAR(15) NOT NULL DEFAULT 'OPEN',
  closed_at           TIMESTAMP
);

CREATE TABLE lending.recovery (
  recovery_id       BIGSERIAL PRIMARY KEY,
  loan_id           BIGINT NOT NULL,
  recovery_date     DATE NOT NULL,
  amount_recovered  NUMERIC(14,2) NOT NULL,
  recovery_method   VARCHAR(20)
);

CREATE TABLE lending.write_off (
  write_off_id      BIGSERIAL PRIMARY KEY,
  loan_id           BIGINT NOT NULL UNIQUE,
  write_off_date    DATE NOT NULL,
  write_off_amount  NUMERIC(14,2) NOT NULL,
  approved_by       BIGINT,
  reason            TEXT
);

-- ============================================================================
-- TABLES — general_ledger
-- ============================================================================

CREATE TABLE general_ledger.chart_of_accounts (
  gl_account_id         BIGSERIAL PRIMARY KEY,
  gl_code               VARCHAR(15) UNIQUE NOT NULL,
  gl_name               TEXT NOT NULL,
  account_class         VARCHAR(15) NOT NULL,
  parent_gl_account_id  BIGINT,
  normal_balance        CHAR(1) NOT NULL
);

CREATE TABLE general_ledger.gl_mapping (
  mapping_id             BIGSERIAL PRIMARY KEY,
  transaction_type_code  VARCHAR(20) NOT NULL,
  product_id             BIGINT,
  debit_gl_account_id    BIGINT NOT NULL,
  credit_gl_account_id   BIGINT NOT NULL
);

CREATE TABLE general_ledger.journal_entries (
  entry_id        BIGSERIAL PRIMARY KEY,
  transaction_id  BIGINT NOT NULL,
  gl_account_id   BIGINT NOT NULL,
  account_id      BIGINT,
  debit_credit    CHAR(1) NOT NULL,
  amount          NUMERIC(18,2) NOT NULL,
  posted_at       TIMESTAMP NOT NULL DEFAULT now()
);

CREATE TABLE general_ledger.gl_periods (
  period_id    BIGSERIAL PRIMARY KEY,
  period_code  VARCHAR(10) UNIQUE NOT NULL,
  start_date   DATE NOT NULL,
  end_date     DATE NOT NULL,
  status       VARCHAR(15) NOT NULL DEFAULT 'OPEN'
);

-- ============================================================================
-- TABLES — audit, notification
-- ============================================================================

CREATE TABLE audit.audit_logs (
  audit_id     BIGSERIAL PRIMARY KEY,
  table_name   TEXT NOT NULL,
  record_id    BIGINT NOT NULL,
  action       VARCHAR(10) NOT NULL,
  changed_by   TEXT NOT NULL,
  changed_at   TIMESTAMP NOT NULL DEFAULT now(),
  old_value    JSONB,
  new_value    JSONB
);

CREATE TABLE notification.notifications (
  notification_id        BIGSERIAL PRIMARY KEY,
  customer_id             BIGINT NOT NULL,
  channel_code            VARCHAR(15),
  notification_type       VARCHAR(30),
  content_reference       TEXT,
  related_transaction_id  BIGINT,
  sent_at                 TIMESTAMP NOT NULL DEFAULT now(),
  delivery_status         VARCHAR(15) NOT NULL DEFAULT 'SENT'
);

-- ============================================================================
-- FOREIGN KEYS
-- ============================================================================

ALTER TABLE master.countries ADD FOREIGN KEY (currency_code) REFERENCES master.currencies(currency_code);
ALTER TABLE master.holiday_calendar ADD FOREIGN KEY (country_code) REFERENCES master.countries(country_code);
ALTER TABLE master.exchange_rates ADD FOREIGN KEY (base_currency) REFERENCES master.currencies(currency_code);
ALTER TABLE master.exchange_rates ADD FOREIGN KEY (quote_currency) REFERENCES master.currencies(currency_code);
ALTER TABLE master.products ADD FOREIGN KEY (currency_code) REFERENCES master.currencies(currency_code);
ALTER TABLE master.sanctions_watchlist ADD FOREIGN KEY (nationality) REFERENCES master.countries(country_code);

ALTER TABLE core.branches ADD FOREIGN KEY (country_code) REFERENCES master.countries(country_code);
ALTER TABLE core.atms ADD FOREIGN KEY (branch_id) REFERENCES core.branches(branch_id);
ALTER TABLE core.employees ADD FOREIGN KEY (branch_id) REFERENCES core.branches(branch_id);

ALTER TABLE core.customers ADD FOREIGN KEY (nationality) REFERENCES master.countries(country_code);
ALTER TABLE core.customers ADD FOREIGN KEY (onboarding_branch_id) REFERENCES core.branches(branch_id);

ALTER TABLE core.customer_addresses ADD FOREIGN KEY (customer_id) REFERENCES core.customers(customer_id);
ALTER TABLE core.customer_addresses ADD FOREIGN KEY (country_code) REFERENCES master.countries(country_code);
ALTER TABLE core.customer_contacts ADD FOREIGN KEY (customer_id) REFERENCES core.customers(customer_id);
ALTER TABLE core.customer_employment ADD FOREIGN KEY (customer_id) REFERENCES core.customers(customer_id);
ALTER TABLE core.customer_income ADD FOREIGN KEY (customer_id) REFERENCES core.customers(customer_id);
ALTER TABLE core.customer_income ADD FOREIGN KEY (currency_code) REFERENCES master.currencies(currency_code);
ALTER TABLE core.customer_documents ADD FOREIGN KEY (customer_id) REFERENCES core.customers(customer_id);
ALTER TABLE core.customer_documents ADD FOREIGN KEY (issuing_country) REFERENCES master.countries(country_code);
ALTER TABLE core.customer_documents ADD FOREIGN KEY (verified_by) REFERENCES core.employees(employee_id);
ALTER TABLE core.customer_kyc ADD FOREIGN KEY (customer_id) REFERENCES core.customers(customer_id);
ALTER TABLE core.customer_kyc ADD FOREIGN KEY (reviewed_by) REFERENCES core.employees(employee_id);
ALTER TABLE core.customer_risk_profile ADD FOREIGN KEY (customer_id) REFERENCES core.customers(customer_id);
ALTER TABLE core.customer_risk_profile ADD FOREIGN KEY (assigned_by) REFERENCES core.employees(employee_id);

ALTER TABLE core.accounts ADD FOREIGN KEY (customer_id) REFERENCES core.customers(customer_id);
ALTER TABLE core.accounts ADD FOREIGN KEY (product_id) REFERENCES master.products(product_id);
ALTER TABLE core.accounts ADD FOREIGN KEY (branch_id) REFERENCES core.branches(branch_id);
ALTER TABLE core.accounts ADD FOREIGN KEY (currency_code) REFERENCES master.currencies(currency_code);

ALTER TABLE core.beneficiaries ADD FOREIGN KEY (customer_id) REFERENCES core.customers(customer_id);
ALTER TABLE core.beneficiaries ADD FOREIGN KEY (beneficiary_bank_country) REFERENCES master.countries(country_code);
ALTER TABLE core.cards ADD FOREIGN KEY (account_id) REFERENCES core.accounts(account_id);

ALTER TABLE security.registered_devices ADD FOREIGN KEY (customer_id) REFERENCES core.customers(customer_id);
ALTER TABLE security.login_sessions ADD FOREIGN KEY (customer_id) REFERENCES core.customers(customer_id);
ALTER TABLE security.login_sessions ADD FOREIGN KEY (device_id) REFERENCES security.registered_devices(device_id);
ALTER TABLE security.security_actions ADD FOREIGN KEY (customer_id) REFERENCES core.customers(customer_id);
ALTER TABLE security.security_actions ADD FOREIGN KEY (account_id) REFERENCES core.accounts(account_id);
ALTER TABLE security.security_actions ADD FOREIGN KEY (card_id) REFERENCES core.cards(card_id);
ALTER TABLE security.security_actions ADD FOREIGN KEY (performed_by) REFERENCES core.employees(employee_id);
ALTER TABLE security.watchlist_screenings ADD FOREIGN KEY (customer_id) REFERENCES core.customers(customer_id);
ALTER TABLE security.watchlist_screenings ADD FOREIGN KEY (watchlist_entry_id) REFERENCES master.sanctions_watchlist(watchlist_entry_id);
ALTER TABLE security.watchlist_screenings ADD FOREIGN KEY (reviewed_by) REFERENCES core.employees(employee_id);

ALTER TABLE payments.transactions ADD FOREIGN KEY (account_id) REFERENCES core.accounts(account_id);
ALTER TABLE payments.transactions ADD FOREIGN KEY (counterparty_account_id) REFERENCES core.accounts(account_id);
ALTER TABLE payments.transactions ADD FOREIGN KEY (beneficiary_id) REFERENCES core.beneficiaries(beneficiary_id);
ALTER TABLE payments.transactions ADD FOREIGN KEY (card_id) REFERENCES core.cards(card_id);
ALTER TABLE payments.transactions ADD FOREIGN KEY (atm_id) REFERENCES core.atms(atm_id);
ALTER TABLE payments.transactions ADD FOREIGN KEY (branch_id) REFERENCES core.branches(branch_id);
ALTER TABLE payments.transactions ADD FOREIGN KEY (device_id) REFERENCES security.registered_devices(device_id);
ALTER TABLE payments.transactions ADD FOREIGN KEY (transaction_type_code) REFERENCES payments.transaction_types(transaction_type_code);
ALTER TABLE payments.transactions ADD FOREIGN KEY (channel_code) REFERENCES payments.channels(channel_code);
ALTER TABLE payments.transactions ADD FOREIGN KEY (currency_code) REFERENCES master.currencies(currency_code);
ALTER TABLE payments.transactions ADD FOREIGN KEY (reversal_of_transaction_id) REFERENCES payments.transactions(transaction_id);
ALTER TABLE payments.standing_instructions ADD FOREIGN KEY (account_id) REFERENCES core.accounts(account_id);
ALTER TABLE payments.standing_instructions ADD FOREIGN KEY (beneficiary_id) REFERENCES core.beneficiaries(beneficiary_id);

ALTER TABLE core.complaints ADD FOREIGN KEY (customer_id) REFERENCES core.customers(customer_id);
ALTER TABLE core.complaints ADD FOREIGN KEY (account_id) REFERENCES core.accounts(account_id);
ALTER TABLE core.complaints ADD FOREIGN KEY (related_transaction_id) REFERENCES payments.transactions(transaction_id);
ALTER TABLE core.complaints ADD FOREIGN KEY (handled_by) REFERENCES core.employees(employee_id);

ALTER TABLE deposits.term_deposits ADD FOREIGN KEY (account_id) REFERENCES core.accounts(account_id);
ALTER TABLE deposits.deposit_interest_postings ADD FOREIGN KEY (term_deposit_id) REFERENCES deposits.term_deposits(term_deposit_id);
ALTER TABLE deposits.deposit_interest_postings ADD FOREIGN KEY (account_id) REFERENCES core.accounts(account_id);
ALTER TABLE deposits.deposit_interest_postings ADD FOREIGN KEY (transaction_id) REFERENCES payments.transactions(transaction_id);

ALTER TABLE lending.loan_applications ADD FOREIGN KEY (customer_id) REFERENCES core.customers(customer_id);
ALTER TABLE lending.loan_applications ADD FOREIGN KEY (product_id) REFERENCES master.products(product_id);
ALTER TABLE lending.loan_applications ADD FOREIGN KEY (decision_by) REFERENCES core.employees(employee_id);
ALTER TABLE lending.loans ADD FOREIGN KEY (application_id) REFERENCES lending.loan_applications(application_id);
ALTER TABLE lending.loans ADD FOREIGN KEY (customer_id) REFERENCES core.customers(customer_id);
ALTER TABLE lending.loans ADD FOREIGN KEY (disbursement_account_id) REFERENCES core.accounts(account_id);
ALTER TABLE lending.loans ADD FOREIGN KEY (product_id) REFERENCES master.products(product_id);
ALTER TABLE lending.loan_guarantors ADD FOREIGN KEY (loan_id) REFERENCES lending.loans(loan_id);
ALTER TABLE lending.loan_guarantors ADD FOREIGN KEY (guarantor_customer_id) REFERENCES core.customers(customer_id);
ALTER TABLE lending.collateral ADD FOREIGN KEY (loan_id) REFERENCES lending.loans(loan_id);
ALTER TABLE lending.repayment_schedule ADD FOREIGN KEY (loan_id) REFERENCES lending.loans(loan_id);
ALTER TABLE lending.loan_payments ADD FOREIGN KEY (loan_id) REFERENCES lending.loans(loan_id);
ALTER TABLE lending.loan_payments ADD FOREIGN KEY (schedule_id) REFERENCES lending.repayment_schedule(schedule_id);
ALTER TABLE lending.loan_payments ADD FOREIGN KEY (transaction_id) REFERENCES payments.transactions(transaction_id);
ALTER TABLE lending.collections ADD FOREIGN KEY (loan_id) REFERENCES lending.loans(loan_id);
ALTER TABLE lending.collections ADD FOREIGN KEY (assigned_to) REFERENCES core.employees(employee_id);
ALTER TABLE lending.recovery ADD FOREIGN KEY (loan_id) REFERENCES lending.loans(loan_id);
ALTER TABLE lending.write_off ADD FOREIGN KEY (loan_id) REFERENCES lending.loans(loan_id);
ALTER TABLE lending.write_off ADD FOREIGN KEY (approved_by) REFERENCES core.employees(employee_id);

ALTER TABLE general_ledger.chart_of_accounts ADD FOREIGN KEY (parent_gl_account_id) REFERENCES general_ledger.chart_of_accounts(gl_account_id);
ALTER TABLE general_ledger.gl_mapping ADD FOREIGN KEY (transaction_type_code) REFERENCES payments.transaction_types(transaction_type_code);
ALTER TABLE general_ledger.gl_mapping ADD FOREIGN KEY (product_id) REFERENCES master.products(product_id);
ALTER TABLE general_ledger.gl_mapping ADD FOREIGN KEY (debit_gl_account_id) REFERENCES general_ledger.chart_of_accounts(gl_account_id);
ALTER TABLE general_ledger.gl_mapping ADD FOREIGN KEY (credit_gl_account_id) REFERENCES general_ledger.chart_of_accounts(gl_account_id);
ALTER TABLE general_ledger.journal_entries ADD FOREIGN KEY (transaction_id) REFERENCES payments.transactions(transaction_id);
ALTER TABLE general_ledger.journal_entries ADD FOREIGN KEY (gl_account_id) REFERENCES general_ledger.chart_of_accounts(gl_account_id);
ALTER TABLE general_ledger.journal_entries ADD FOREIGN KEY (account_id) REFERENCES core.accounts(account_id);

ALTER TABLE notification.notifications ADD FOREIGN KEY (customer_id) REFERENCES core.customers(customer_id);
ALTER TABLE notification.notifications ADD FOREIGN KEY (channel_code) REFERENCES payments.channels(channel_code);
ALTER TABLE notification.notifications ADD FOREIGN KEY (related_transaction_id) REFERENCES payments.transactions(transaction_id);

-- ============================================================================
-- INDEXES
-- ============================================================================

CREATE INDEX idx_customers_status ON core.customers(customer_status);
CREATE INDEX idx_addr_customer ON core.customer_addresses(customer_id);
CREATE INDEX idx_addr_country ON core.customer_addresses(country_code);
CREATE INDEX idx_contact_customer ON core.customer_contacts(customer_id);
CREATE UNIQUE INDEX uq_contact_primary ON core.customer_contacts(customer_id, contact_type) WHERE is_primary;
CREATE INDEX idx_employment_customer ON core.customer_employment(customer_id);
CREATE INDEX idx_income_customer ON core.customer_income(customer_id, declared_at);
CREATE INDEX idx_doc_customer ON core.customer_documents(customer_id);
CREATE INDEX idx_doc_expiry ON core.customer_documents(expiry_date);
CREATE INDEX idx_kyc_customer ON core.customer_kyc(customer_id);
CREATE INDEX idx_kyc_review_due ON core.customer_kyc(next_review_due);
CREATE INDEX idx_riskprofile_customer ON core.customer_risk_profile(customer_id, assigned_at);
CREATE INDEX idx_atm_branch ON core.atms(branch_id);
CREATE INDEX idx_employee_branch ON core.employees(branch_id);
CREATE INDEX idx_account_customer ON core.accounts(customer_id);
CREATE INDEX idx_account_product ON core.accounts(product_id);
CREATE INDEX idx_account_status ON core.accounts(account_status);
CREATE INDEX idx_benef_customer ON core.beneficiaries(customer_id);
CREATE INDEX idx_card_account ON core.cards(account_id);
CREATE INDEX idx_complaint_customer ON core.complaints(customer_id);
CREATE INDEX idx_complaint_status ON core.complaints(status);

CREATE INDEX idx_txn_account_date ON payments.transactions(account_id, value_date);
CREATE INDEX idx_txn_posted_at ON payments.transactions(posted_at);
CREATE INDEX idx_txn_card ON payments.transactions(card_id);
CREATE INDEX idx_txn_device ON payments.transactions(device_id);

CREATE INDEX idx_dip_account ON deposits.deposit_interest_postings(account_id);

CREATE INDEX idx_loanapp_customer ON lending.loan_applications(customer_id);
CREATE INDEX idx_loans_customer ON lending.loans(customer_id);
CREATE INDEX idx_loans_status ON lending.loans(loan_status);
CREATE INDEX idx_schedule_loan ON lending.repayment_schedule(loan_id);
CREATE INDEX idx_payments_loan ON lending.loan_payments(loan_id);

CREATE INDEX idx_journal_txn ON general_ledger.journal_entries(transaction_id);
CREATE INDEX idx_journal_account ON general_ledger.journal_entries(account_id);

CREATE INDEX idx_device_customer ON security.registered_devices(customer_id);
CREATE INDEX idx_session_customer ON security.login_sessions(customer_id);
CREATE INDEX idx_secaction_customer ON security.security_actions(customer_id);
CREATE INDEX idx_screening_customer ON security.watchlist_screenings(customer_id);

CREATE INDEX idx_audit_table_record ON audit.audit_logs(table_name, record_id);
CREATE INDEX idx_audit_changed_at ON audit.audit_logs(changed_at);

CREATE INDEX idx_notification_customer ON notification.notifications(customer_id);

-- ============================================================================
-- TRIGGER — keeps core.accounts balance columns live as journal_entries post.
-- This is the only "computed" column in the schema, and it is arithmetic
-- bookkeeping (sum of ledger entries), not a model output.
-- ============================================================================

CREATE OR REPLACE FUNCTION core.apply_journal_entry() RETURNS TRIGGER AS $$
BEGIN
  IF NEW.account_id IS NOT NULL THEN
    UPDATE core.accounts
    SET ledger_balance = ledger_balance + CASE WHEN NEW.debit_credit = 'C' THEN NEW.amount ELSE -NEW.amount END,
        available_balance = available_balance + CASE WHEN NEW.debit_credit = 'C' THEN NEW.amount ELSE -NEW.amount END
    WHERE account_id = NEW.account_id;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_apply_journal_entry
AFTER INSERT ON general_ledger.journal_entries
FOR EACH ROW EXECUTE FUNCTION core.apply_journal_entry();
