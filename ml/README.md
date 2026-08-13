# PD (probability-of-default) forecasting

A standalone, offline ML pipeline: extract features from `core_bank`,
train a default-risk classifier, save the artifact to disk — no write-
back to the database anywhere in this directory. Per the project's
standing rule, `core_bank` stores only operational business records; a
computed score is never persisted.

**Two model artifacts exist side by side, on purpose:**

| File | Trained by | Consumed by | Feature set |
|---|---|---|---|
| `ml/models/pd_model.joblib` | the original `train.py` (this file's original history, kept below) | `services/credit_management/app/chat/risk_model.py` — the live chatbot's `estimate_default_risk` tool | small: amount/tenure/age/income/employment/gender/marital/risk_category |
| `ml/models/credit_risk_model.joblib` | the current `train.py` (2026-08-12 rewrite, see below) | nothing in the live service yet — an experimentation/evaluation artifact | full: FOIR/DTI/credit-history/LTV/collateral, see below |

`train.py` was rewritten to build the richer model, but it deliberately
writes to the *new* filename rather than overwriting `pd_model.joblib` —
`risk_model.py`'s SQL only computes the small, original feature set, so
overwriting the file it loads would have broken the live chat tool with a
`KeyError` the next time someone asked about their default risk.
Repointing `risk_model.py` at the richer model (which would need its
`_CUSTOMER_QUERY` extended to compute FOIR/DTI/history/collateral live,
the same way `database/seeders/generate_data.py`'s generator does) is a
deliberate follow-up someone should choose to do, not a side effect of a
training run.

## 2026-08-12 — from random approval to a deterministic credit-risk generator

Before this change, `database/seeders/generate_data.py` decided every
synthetic loan's approval with `approved = random.random() < 0.70` —
completely independent of income, obligations, employment, KYC, or
sanctions status. `ml/pd_model/extract_features.py`'s target was
`loan_status IN ('DEFAULTED','WRITTEN_OFF')` — the loan's eventual final
status, with no 12-month window and no explicit handling for loans too
young to have a knowable outcome yet.

**What changed** (full design in the plan this was implemented from):

- **`database/seeders/credit/`** (new): `rules.py` (product-aware hard
  rules — KYC, sanctions, age, income, credit score, employment tenure,
  LTV, LTI — thresholds copied verbatim from the four live
  `services/credit_management` plugins where one exists, new thresholds
  for `SME_LOAN` where none did), `affordability.py` (FOIR/DTI/LTV via the
  *same* `app/core_engine/calculations.py` functions the live engine
  uses, imported directly rather than reimplemented), `validation.py`
  (the data-quality report — decision funnel, default rate by FOIR/DTI/
  product/employment band, EMI/FOIR/LTV consistency checks, integrity
  checks).
- **`generate_data.py`**: applications are now decided by
  `credit.rules.evaluate_hard_rules` + `decide_application` — real
  APPROVE/REFER/DECLINE, with `lending.application_reviews` populated for
  the first time. Applications are processed in `application_date` order
  (not random draw order) so a customer's 2nd/3rd loan correctly sees
  their *own prior* loans' existing EMI, default history, and DPD — not
  their final lifetime totals, which would leak a later loan's existence
  into an earlier decision. `default_probability()` gained FOIR/DTI/
  credit-history/LTV terms on top of its existing employment/burden/age
  factors. Repayment simulation now has three risk tiers (clean / scattered
  late payments / escalating DPD) instead of a binary "pays fine or goes
  fully overdue from one point on."
- **`extract_features.py`**: target is now `default_12m` — 1 if a loan
  hits 90+ DPD or gets written off within 365 days of `disbursed_at`, 0 if
  it reaches the 365-day mark clean, **excluded (not labeled 0)** if fewer
  than 365 days have elapsed. Every feature is read straight out of
  `lending.loan_applications.application_payload`, which the generator now
  populates with the exact as-of-application-date values its own decision
  used — a single source of truth for the leakage-sensitive "as of"
  computation, not a second SQL implementation that could drift from it.
- **`train.py`**: adds RandomForest, XGBoost, LightGBM alongside
  LogisticRegression/HistGradientBoostingClassifier; strictly chronological
  train/val/test split (see below for why it's proportional, not fixed
  calendar years); full evaluation (ROC-AUC, PR-AUC, KS, Gini, Brier,
  calibration, precision/recall/F1, confusion matrix) on all three splits;
  SHAP alongside built-in feature importance; a runtime assertion that
  `loan_status`/`overdue_days` never reach the feature matrix.

### Why the temporal split is proportional (70/15/15), not fixed calendar years

The maturity requirement (365 days observed since `disbursed_at`) caps how
recent an application can be and still have a known `default_12m` label —
with `TODAY` fixed at 2026-08-06 in the generator, no application newer
than roughly mid-2025 can be mature yet. A fixed "2022-2024 train / 2025
val / 2026 test" split (the spec's own example) left the test fold
**empty** on first run — not a bug, just what correctly respecting
censoring does to how far the label-bearing data reaches. `temporal_split()`
in `train.py` instead sorts by `application_date` and cuts at the 70th/85th
percentile by position — still strictly chronological (test is always the
latest slice, never seen in training or model selection), just sized to
whatever range the mature population actually covers.

## 2026-08-12, second pass — gap audit against a more detailed spec

A follow-up review (mandatory-rules/affordability/ML-risk/decision-policy
layering, explicit per-feature leakage audit, Step 21's full data-quality
checklist) against the pipeline above found and fixed real, verified gaps
— not a redesign, additive on top of everything in the section above:

- **LTI was enforced but never stored.** `evaluate_hard_rules` already
  checked an LTI-style ceiling, but the ratio itself
  (`requested_amount / annual_income`) was never computed as a value, so
  it couldn't be in `application_payload` or the training set despite
  being an explicitly required column. Added to `credit/affordability.py`'s
  `CreditMetrics`, the generator's payload, `extract_features.py`, and
  `train.py`'s `NUMERIC_FEATURES`.
- **`income_stability`** added as a categorical feature (STABLE/VARIABLE/
  NONE/UNKNOWN, derived from `employment_type`) — `income_trend` was
  **not** added: this schema has exactly one income record per customer,
  no multi-period history to derive a trend from, and fabricating one
  would mean a new table, against this pass's own constraints. Documented
  as a real limitation, not solved.
- **Two new mandatory rules**, both using data that already existed with
  real variance rather than anything fabricated: `required_documents`
  (REFER if the customer has no `PROOF_OF_ADDRESS` on file — ~40% of
  customers genuinely don't, an existing artifact of the customer
  generator's own `0.6` probability, not new) and `collateral_provided`
  (DECLINE if a secured-product applicant has no collateral valuation at
  all — ~4% of secured applications now, a new but small and clearly
  documented probability, distinct from LTV being too high).
- **`credit/validation.py`** gained negative-income, DTI-mismatch,
  LTI-mismatch, and missing-mandatory-feature-on-disbursed-loan checks.
  `extract_features.py` gained a hard assertion that `default_12m` is
  always exactly 0 or 1 for every mature row.

### A real bug this pass's own new validation check caught

Adding `required_documents` as a REFER-triggering gate *before* the
income-availability gate was itself a bug: a customer with **zero income**
who also happened to lack a proof-of-address document got REFERred for
the document reason, silently skipping the income check entirely — and
on the ~55% chance a manual review cleared the referral, an unemployed
applicant with no income on file could get **approved and disbursed**.
`credit/validation.py`'s new "disbursed loans missing a mandatory feature"
check found 3 such loans (all `UNEMPLOYED`, `monthly_income = 0`,
`foir = NULL`, `status = APPROVED`) on the very first re-seed after adding
the rule. Root cause confirmed by direct query before fixing, not guessed.
**Fix:** reordered `evaluate_hard_rules` so income-availability — the more
fundamental blocker, since affordability can't be assessed at all without
it — is checked before the newer, less severe `required_documents` gate,
not by special-casing the interaction. Re-seeded and re-verified: the
check is 0/0 and no `UNEMPLOYED` customer appears in the disbursed loan
book at all anymore.

### Current results (`credit_risk_model.joblib`)

204 mature, labeled loans (of 243 disbursed — both numbers grew from the
first pass's 157/135 now that `required_documents`/`collateral_provided`
correctly route more applications through REFER→review instead of an
immediate decline). Split: train=142 (13.4%), val=31 (12.9%), test=31
(16.1%). Best model on validation PR-AUC: **HistGradientBoostingClassifier**
(val ROC-AUC/PR-AUC both 1.000; test ROC-AUC 0.89, PR-AUC 0.62).

**Read the train/val 1.000 scores as a loud circularity signal, not a
success** — this is the label-generation-circularity caveat below taken
to its most visible extreme yet. `default_probability()` uses FOIR, DTI,
LTI (new), previous-default-count, max-previous-DPD, and credit-history-
months directly, and this pass added several *more* of those exact
signals (`dpd_30/60/90_count`, `lti`) as trained features. A powerful
tree ensemble achieving perfect separation on 142 rows against a label
that's a bounded-probability function of almost exactly those columns is
expected, not a sign the model has learned anything about real-world
credit risk — the held-out test split (ROC-AUC 0.89, still strong but not
perfect) is the more honest number, precisely because a few of its 31
rows include enough independent randomness in the underlying probability
draw to not be perfectly separable.

Top features by SHAP: **requested_tenure, LTI, FOIR, employment_months** —
LTI ranking second confirms the newly-added feature is doing real,
substantial work, not sitting unused.

### Old vs. new default rate — a good sign, not a discrepancy

The generator's own validation report (`credit/validation.py`) shows a
23.6% "ever DEFAULTED/WRITTEN_OFF" rate across all 157 disbursed loans —
close to the 22% UCI-anchored base rate by design. `default_12m`'s 12.6%
rate is meaningfully *lower*, and that's correct, not a bug: it only counts
defaults that surfaced within the first 12 months, while "ever defaulted"
counts loans whose `default_after` month landed anywhere in their full
tenure (up to 240 months for `HOME_LOAN`). The two numbers measuring
different things and disagreeing is exactly what a properly time-boxed
target should do relative to a loose "ever bad" status.

---

## Original baseline (`pd_model.joblib`) — still what the live chat uses

Everything below this line documents the original, smaller-feature-set
pipeline and its incidents. It's still accurate for `pd_model.joblib` and
`risk_model.py`, which are unchanged by the 2026-08-12 work above.

The saved artifact (`ml/models/pd_model.joblib`) is loaded **in-process**
by `services/credit_management/app/chat/risk_model.py` and surfaced
through the chatbot's `estimate_default_risk` tool — but the model itself
is still built and versioned entirely here, offline, with no write-back to
the database. The computed score is never persisted — computed fresh per
request, appears only in the chat reply text, and is deliberately
excluded from the conversation log file (see
`TOOLS_EXEMPT_FROM_RESULT_LOGGING` in `agent.py`).

## Setup

```
pip install -r ml/requirements.txt
```

(Any Python environment works — these scripts were developed and run
against the project's global Python install, not the credit_management
service's `.venv`, since that venv doesn't have pandas/scikit-learn and
doesn't need to.)

## Run it

```
cd ml/pd_model
python extract_features.py   # -> ml/data/training/pd_dataset.csv
python train.py               # -> ml/models/pd_model.joblib
```

## What's in `ml/data/external/`

Real, public credit-risk datasets (UCI German Credit, UCI Taiwan credit
card default) — downloaded to calibrate `database/seeders/generate_data.py`'s
synthetic default-rate logic against real-world statistics. See that
directory's own README for details and licensing. Not used directly in
training below (different population, different feature set) — they were
the reference point for fixing the synthetic generator, not a training
set for this model.

## The dataset

`extract_features.py` joins `lending.loans` (label) with
`lending.loan_applications`, `master.products`, `core.customers`,
`core.customer_employment`, `core.customer_income`, and
`core.customer_risk_profile` — **only loans with a resolved outcome**
(`CLOSED`, `DEFAULTED`, `WRITTEN_OFF`). Still-`ACTIVE` loans are excluded:
their eventual outcome isn't known yet, and labeling them "good" would be
wrong. A real production model would handle this properly via survival
analysis; this baseline just excludes them, which is standard for a first
pass but introduces the censoring bias discussed below.

Current extract: **184 resolved loans, 44% bad rate** (much of the still-
`ACTIVE` book will resolve bad or good over time — this 44% is not the
same number as the ~22% target discussed when calibrating the generator;
see below for why). `train.py` further excludes `HOME_LOAN` from the
174 rows it actually trains on — see the incident below.

## Incident: a real applicant got flagged 77% risk after a clean APPROVE

Live in the chatbot, an applicant with strong financials (FOIR 27.3%, LTV
40%, verified income) was correctly `APPROVE`d by the deterministic
engine, then `estimate_default_risk` called the same application **77.1%
default probability, HIGH risk** for a `HOME_LOAN`. That gap was too large
to be normal model noise, so it was investigated rather than dismissed.

**Root cause, confirmed with data, not guessed:** every one of
`HOME_LOAN`'s 10 resolved training outcomes was `WRITTEN_OFF`/`DEFAULTED`
— zero `CLOSED`. That's not bad luck, it's structural: `HOME_LOAN` tenures
run 60-240 months, but the seeder's earliest application is 2022-01-01
and "today" is 2026-08-06 — under 5 years. **No home loan in this dataset
could mathematically have reached `CLOSED` yet**, at any tenure. The only
way a home loan appears "resolved" at all is by going bad early, so the
training data told the model "`HOME_LOAN` = 100% bad" — an artifact of
the observation window, not a risk signal. `requested_tenure_months` had
picked up a large, wrong-signed coefficient (longer tenure → *lower* EMI
burden in the real generating rule, but the model had learned longer
tenure → higher risk) because tenure and product type were confounded.

**Fix:** `STRUCTURALLY_CENSORED_PRODUCTS = {"HOME_LOAN"}` in `train.py`
excludes it from training entirely (not down-weighted — a product with
zero outcome variance can't teach the model anything real). The trained
product-code list is saved into the model bundle
(`trained_product_codes`), and `risk_model.py` checks against it before
scoring — a customer asking about a `HOME_LOAN` now gets an honest "not
enough mature data for this product yet" instead of a number.

**Same investigation surfaced a second issue while explaining the
first:** `employer_sector` (~12 categories over ~174 rows) was carrying
some of the model's largest coefficients despite never being part of
`default_probability()`'s label-generating rule at all — classic
overfitting to noise on a small, high-cardinality categorical. Dropped
from the feature set entirely (see `train.py`'s comment on
`CATEGORICAL_FEATURES`); `gender`/`marital_status`/`risk_category` are
left in as the intended "does this model overfit noise" check (per the
circularity caveat below), but `employer_sector`'s coefficients showed
it was actually happening, not just a risk to watch for.

## Two honest caveats — read before trusting the AUC number

**1. Label-generation circularity.** `default_probability()` in
`generate_data.py` sets each synthetic loan's bad/good odds directly from
`employment_type`, an income-to-EMI burden ratio, and `age_at_application`
— the exact features this model trains on. A model finding signal in
those columns is recovering a known synthetic rule, not discovering real
credit risk. `gender`, `marital_status`, and `risk_category` were **not**
part of that generating rule — they're in the feature set as a check: if
the model gives them near-zero importance, that's evidence it isn't just
fitting noise, not evidence of real-world skill either way. **None of
this transfers to real applicants** — that would require training on
real historical outcomes (or at minimum validating against them), which
is exactly why `ml/data/external/` exists as the next reference point.

**2. Right-censoring dilutes the signal more than expected.** Whether a
loan reaches `CLOSED` depends heavily on whether it started early/short
enough to have *already fully amortized* by today — not on its risk
profile. A genuinely low-risk loan that's only 6 months into a 36-month
term is still `ACTIVE` (correctly excluded), not `CLOSED`. So among
*resolved* loans, `CLOSED` isn't a clean stand-in for "was low-risk" —
it's contaminated by origination timing. `HOME_LOAN` above is this bias
taken to its logical extreme (100% instead of just "diluted"), which is
exactly what made it visible enough to catch — the same bias likely still
inflates the bad rate for the remaining products to a lesser degree.
Fixing this properly means survival analysis (time-to-default) or
restricting to a cohort old enough that most loans have resolved one way
or another — noted as a next step below, not fixed here.

## Current baseline results

| Model | Test ROC-AUC |
|---|---|
| Logistic Regression (`class_weight="balanced"`) | ~0.66 |
| HistGradientBoostingClassifier | ~0.58 |

174 rows (`HOME_LOAN` excluded) split 70/30 leaves ~53 test examples —
logistic regression wins on a dataset this small and sparse; not enough
data for a boosted-tree model to reliably outperform a simpler linear
one. The saved artifact (`ml/models/pd_model.joblib`) is whichever model
won on the held-out split, refit on the full (non-`HOME_LOAN`) dataset
afterward.

## Loading the saved model

```python
import joblib
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent / "ml" / "pd_model"))
from train import add_engineered_features  # implied_emi / burden_ratio

bundle = joblib.load("ml/models/pd_model.joblib")
pipeline = bundle["pipeline"]

new_data = add_engineered_features(raw_dataframe)  # must include the same raw columns extract_features.py produces
proba_bad = pipeline.predict_proba(new_data[bundle["numeric_features"] + bundle["categorical_features"]])[:, 1]
```

## Natural next steps

1. **Fix the censoring bias properly, not just for `HOME_LOAN`** — either
   survival-analysis framing (time-to-default as the target) or restrict
   training to loans old enough that most of the cohort has resolved.
   Excluding `HOME_LOAN` fixed the one degenerate (100%-bad) case; the
   remaining products likely still carry a smaller version of the same
   bias.
2. **Validate against the real UCI datasets** — not by pooling them (very
   different populations/features), but by checking this model's learned
   relationships (e.g. employment stability → risk) point the same
   direction as the real data's.
3. **More resolved loans** — 174 is workable for a baseline, thin for
   anything beyond logistic regression. Grows naturally as more of the
   currently-`ACTIVE` synthetic loans resolve, or by widening the
   seeder's historical date range.
4. **Re-check remaining categoricals for the same overfitting pattern**
   that caught `employer_sector` — `marital_status` and `risk_category`
   are still in the feature set as the "does this model fit noise" check
   described above; worth revisiting if either starts showing outsized
   coefficients as more data comes in.
