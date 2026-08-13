"""Train and evaluate the credit-risk PD (probability-of-default) model.

IMPORTANT — read before trusting the numbers this prints: every feature
here was read from database/seeders/generate_data.py's own credit-decision
engine output (application_payload), and that same engine's
default_probability() function used several of these exact features
(foir, dti, previous_default_count, max_previous_dpd, credit_history_months,
ltv, employment_type, monthly_income) to decide each synthetic loan's
default_12m outcome. A model trained on this data will substantially
recover that known, documented rule, not discover real-world credit risk —
strong performance here confirms the pipeline and labels are internally
consistent, not that the model has learned anything transferable to a real
portfolio. customer_risk_category was *not* part of the generating rule;
low importance there is the useful signal (the model isn't fitting noise
it was never given a reason to fit). See ml/README.md for the full picture.

Writes ml/models/credit_risk_model.joblib — deliberately NOT
ml/models/pd_model.joblib, which app/chat/risk_model.py (the live chat
service) still loads and scores against a smaller, older feature set.
Overwriting that file here would silently break the live estimate_default_
risk tool (KeyError on a feature risk_model.py's SQL doesn't compute) —
repointing the live service at this richer model is a deliberate follow-up
someone should choose to do, not a side effect of a training run.

Run: python train.py
"""
from __future__ import annotations

import os

import joblib
import numpy as np
import pandas as pd
import shap
from lightgbm import LGBMClassifier
from sklearn.calibration import calibration_curve
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    average_precision_score, brier_score_loss, confusion_matrix, f1_score,
    precision_score, recall_score, roc_auc_score, roc_curve,
)
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler
from xgboost import XGBClassifier

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_PATH = os.path.join(HERE, "..", "data", "training", "pd_dataset.csv")
MODEL_DIR = os.path.join(HERE, "..", "models")
MODEL_PATH = os.path.join(MODEL_DIR, "credit_risk_model.joblib")

NUMERIC_FEATURES = [
    "age_at_application", "employment_months", "monthly_income",
    "existing_loan_count", "existing_monthly_obligations", "existing_outstanding",
    "credit_score", "proposed_amount", "requested_tenure", "foir", "dti", "lti",
    "credit_history_months", "previous_default_count", "max_previous_dpd",
    "dpd_30_count", "dpd_60_count", "dpd_90_count", "repayment_rate", "late_payment_rate",
    "collateral_value", "ltv",
]
CATEGORICAL_FEATURES = [
    "product_code", "employment_type", "income_verified", "income_stability", "customer_risk_category",
]
TARGET = "default_12m"

# Never allowed in the feature matrix — the point of default_12m existing
# at all was to stop training on (or near) the raw outcome fields
# themselves. Checked at runtime against the actual DataFrame columns
# passed to .fit(), not just trusted by convention.
_LEAKAGE_RISK_COLUMNS = {"loan_status", "overdue_days", "rejection_reason", "status"}

# 12-month-window default_12m already resolves the *structural* censoring
# bug the old is_bad/loan_status target had for HOME_LOAN (that target
# needed a loan to reach CLOSED, which a 60-240 month loan structurally
# can't do inside this dataset's history — see ml/README.md). It doesn't
# fully resolve a subtler, milder skew: default_after is drawn uniformly
# across a loan's *full* tenure, so a HOME_LOAN's much wider tenure range
# makes an early (within-12-month) default_after draw proportionally less
# likely than for a short-tenure product, independent of any real
# repayment-risk difference. Not excluded from training (the label is
# well-defined now, unlike before), but worth knowing when reading
# HOME_LOAN's numbers — see ml/README.md.
NOTE_PRODUCTS_WITH_WIDE_TENURE = {"HOME_LOAN"}


def _assert_no_leakage(X: pd.DataFrame) -> None:
    hit = _LEAKAGE_RISK_COLUMNS & set(X.columns)
    if hit:
        raise AssertionError(f"leakage-risk column(s) present in the feature matrix: {hit}")


def build_pipeline(model) -> Pipeline:
    preprocess = ColumnTransformer([
        ("numeric", Pipeline([
            ("impute", SimpleImputer(strategy="median")),
            ("scale", StandardScaler()),
        ]), NUMERIC_FEATURES),
        ("categorical", Pipeline([
            ("impute", SimpleImputer(strategy="constant", fill_value="MISSING")),
            ("encode", OneHotEncoder(handle_unknown="ignore")),
        ]), CATEGORICAL_FEATURES),
    ])
    return Pipeline([("preprocess", preprocess), ("model", model)])


def _ks_statistic(y_true, proba) -> float:
    """Kolmogorov-Smirnov statistic: max separation between the cumulative
    good/bad distributions across score thresholds — a standard credit-risk
    discrimination metric alongside AUC.
    """
    fpr, tpr, _ = roc_curve(y_true, proba)
    return float(np.max(np.abs(tpr - fpr)))


def evaluate_split(name: str, pipeline: Pipeline, X, y) -> dict:
    proba = pipeline.predict_proba(X)[:, 1]
    threshold = 0.5
    preds = (proba >= threshold).astype(int)

    metrics = {
        "n": len(y), "default_rate": float(y.mean()),
        "roc_auc": roc_auc_score(y, proba) if y.nunique() > 1 else float("nan"),
        "pr_auc": average_precision_score(y, proba) if y.nunique() > 1 else float("nan"),
        "ks": _ks_statistic(y, proba) if y.nunique() > 1 else float("nan"),
        "brier": brier_score_loss(y, proba),
        "precision": precision_score(y, preds, zero_division=0),
        "recall": recall_score(y, preds, zero_division=0),
        "f1": f1_score(y, preds, zero_division=0),
    }
    metrics["gini"] = 2 * metrics["roc_auc"] - 1 if not np.isnan(metrics["roc_auc"]) else float("nan")

    cm = confusion_matrix(y, preds, labels=[0, 1])
    print(f"\n=== {name} (n={metrics['n']}, default_rate={metrics['default_rate']:.1%}) ===")
    print(f"  ROC-AUC={metrics['roc_auc']:.3f}  PR-AUC={metrics['pr_auc']:.3f}  KS={metrics['ks']:.3f}  "
          f"Gini={metrics['gini']:.3f}  Brier={metrics['brier']:.4f}")
    print(f"  precision={metrics['precision']:.3f}  recall={metrics['recall']:.3f}  f1={metrics['f1']:.3f}"
          f"  (threshold={threshold})")
    print(f"  confusion matrix [[TN,FP],[FN,TP]]: {cm.tolist()}")

    if y.nunique() > 1:
        frac_pos, mean_pred = calibration_curve(y, proba, n_bins=5, strategy="quantile")
        print("  calibration (predicted vs actual, 5 quantile bins):")
        for mp, fp in zip(mean_pred, frac_pos):
            print(f"    predicted={mp:.3f}  actual={fp:.3f}")

    return metrics


def temporal_split(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Strictly chronological 70/15/15 split by application_date position,
    not fixed calendar-year boundaries — the *maturity* filter in
    extract_features.py (a loan needs 365 days of observed history before
    default_12m is knowable) caps the actually-observable application_date
    range at roughly DATA_AS_OF minus a year, several months short of a
    full "2026" year existing in this data at all. A fixed 2022-2024/2025/
    2026 split would leave the test fold empty — not a bug, just what
    correctly respecting censoring does to how far the label-bearing data
    reaches — so the split is sized proportionally to whatever chronological
    range the mature population actually covers instead. Still genuinely
    temporal: the test fold is always the chronologically latest slice,
    never seen during training or model selection.
    """
    ordered = df.sort_values("application_date").reset_index(drop=True)
    n = len(ordered)
    train_end = int(n * 0.70)
    val_end = int(n * 0.85)
    return ordered.iloc[:train_end], ordered.iloc[train_end:val_end], ordered.iloc[val_end:]


def main() -> None:
    df = pd.read_csv(DATA_PATH, parse_dates=["application_date", "decision_date"])
    X_cols = NUMERIC_FEATURES + CATEGORICAL_FEATURES
    _assert_no_leakage(df[X_cols])

    train_df, val_df, test_df = temporal_split(df)
    print(f"Temporal split (chronological 70/15/15): train={len(train_df)}  val={len(val_df)}  test={len(test_df)}")
    print(f"  train application_date range: {train_df['application_date'].min()} .. {train_df['application_date'].max()}")
    print(f"  val   application_date range: {val_df['application_date'].min()} .. {val_df['application_date'].max()}")
    print(f"  test  application_date range: {test_df['application_date'].min()} .. {test_df['application_date'].max()}")
    for name, split in [("train", train_df), ("val", val_df), ("test", test_df)]:
        rate = split[TARGET].mean() if len(split) else float("nan")
        print(f"  {name} default_12m rate: {rate:.1%}  (n={len(split)})")

    X_train, y_train = train_df[X_cols], train_df[TARGET]
    X_val, y_val = val_df[X_cols], val_df[TARGET]
    X_test, y_test = test_df[X_cols], test_df[TARGET]

    # Measured, not assumed — scale_pos_weight/class_weight reflect the
    # actual train-split imbalance instead of a fixed guess.
    train_default_rate = y_train.mean()
    scale_pos_weight = (1 - train_default_rate) / train_default_rate if train_default_rate > 0 else 1.0
    print(f"\nMeasured train default rate: {train_default_rate:.1%}  ->  scale_pos_weight={scale_pos_weight:.2f}")

    models = {
        "logistic_regression": build_pipeline(LogisticRegression(max_iter=1000, class_weight="balanced")),
        "random_forest": build_pipeline(RandomForestClassifier(
            n_estimators=300, max_depth=6, min_samples_leaf=5, class_weight="balanced", random_state=42,
        )),
        "hist_gradient_boosting": build_pipeline(HistGradientBoostingClassifier(random_state=42)),
        "xgboost": build_pipeline(XGBClassifier(
            n_estimators=300, max_depth=4, learning_rate=0.05, scale_pos_weight=scale_pos_weight,
            eval_metric="logloss", random_state=42,
        )),
        "lightgbm": build_pipeline(LGBMClassifier(
            n_estimators=300, max_depth=4, learning_rate=0.05, scale_pos_weight=scale_pos_weight,
            random_state=42, verbosity=-1,
        )),
    }

    # Model selection on the validation split (2025) by PR-AUC — more
    # informative than ROC-AUC under class imbalance, since it's sensitive
    # to how well the model ranks the minority (default) class specifically.
    best_name, best_pipeline, best_val_pr_auc = None, None, -1.0
    for name, pipeline in models.items():
        pipeline.fit(X_train, y_train)
        val_metrics = evaluate_split(f"{name} / validation (2025)", pipeline, X_val, y_val)
        if val_metrics["pr_auc"] > best_val_pr_auc:
            best_name, best_pipeline, best_val_pr_auc = name, pipeline, val_metrics["pr_auc"]

    print(f"\n{'=' * 70}\nBest model on validation PR-AUC: {best_name} ({best_val_pr_auc:.3f})\n{'=' * 70}")
    print("\nFinal evaluation of the selected model across all three splits:")
    evaluate_split("train (2022-2024)", best_pipeline, X_train, y_train)
    evaluate_split("validation (2025)", best_pipeline, X_val, y_val)
    evaluate_split("test (chronologically latest 15%, future-relative-to-training)", best_pipeline, X_test, y_test)

    # Refit on train+val only (never on test) before saving — test stays
    # a genuine, never-trained-on holdout for the numbers printed above to
    # mean anything.
    X_train_val = pd.concat([X_train, X_val])
    y_train_val = pd.concat([y_train, y_val])
    best_pipeline.fit(X_train_val, y_train_val)

    os.makedirs(MODEL_DIR, exist_ok=True)
    joblib.dump({
        "pipeline": best_pipeline, "numeric_features": NUMERIC_FEATURES,
        "categorical_features": CATEGORICAL_FEATURES,
        "trained_product_codes": sorted(df["product_code"].unique().tolist()),
        "target": TARGET,
    }, MODEL_PATH)
    print(f"\nSaved -> {MODEL_PATH}")

    _report_feature_importance(best_name, best_pipeline, X_train_val)


def _report_feature_importance(model_name: str, pipeline: Pipeline, X_sample: pd.DataFrame) -> None:
    """Built-in importance (coefficients or impurity/gain, depending on the
    model) plus SHAP for the winning model if it's tree-based. Association,
    not causation — these describe what the model leaned on to separate
    the classes in *this* dataset, not a real-world causal claim.
    """
    model = pipeline.named_steps["model"]
    feature_names = pipeline.named_steps["preprocess"].get_feature_names_out()

    is_linear = hasattr(model, "coef_")
    print(f"\n=== Feature importance ({model_name}) ===")
    if is_linear:
        coefs = model.coef_[0]
        top = sorted(zip(feature_names, coefs), key=lambda t: abs(t[1]), reverse=True)[:15]
        for feat, coef in top:
            print(f"  {feat:45s} {coef:+.3f}")
    elif hasattr(model, "feature_importances_"):
        importances = model.feature_importances_
        top = sorted(zip(feature_names, importances), key=lambda t: t[1], reverse=True)[:15]
        for feat, imp in top:
            print(f"  {feat:45s} {imp:.4f}")
    else:
        # HistGradientBoostingClassifier has neither coef_ nor
        # feature_importances_ in sklearn — still a tree ensemble, still
        # fully supported by shap.TreeExplainer below, just no built-in
        # ranking to print here.
        print(f"  ({model_name} exposes no built-in importance attribute — see SHAP below)")

    if is_linear:
        print("\n(SHAP skipped — TreeExplainer needs a tree-based model; the winner was linear.)")
        return

    print(f"\n=== SHAP mean |value| (top 15, {model_name}) ===")
    try:
        X_transformed = pipeline.named_steps["preprocess"].transform(X_sample)
        # Sample for speed — SHAP on a tree ensemble is O(n * trees), and a
        # few hundred rows is plenty to rank feature importance stably.
        sample_n = min(300, X_transformed.shape[0])
        rng = np.random.RandomState(42)
        idx = rng.choice(X_transformed.shape[0], size=sample_n, replace=False)
        X_shap = X_transformed[idx] if not hasattr(X_transformed, "toarray") else X_transformed[idx].toarray()

        explainer = shap.TreeExplainer(model)
        shap_values = explainer.shap_values(X_shap)
        if isinstance(shap_values, list):  # older shap: [class0_array, class1_array]
            shap_values = shap_values[1]
        elif shap_values.ndim == 3:  # newer shap on multi-output trees: (n_samples, n_features, n_classes)
            shap_values = shap_values[:, :, 1]
        mean_abs = np.abs(shap_values).mean(axis=0)
        top = sorted(zip(feature_names, mean_abs), key=lambda t: t[1], reverse=True)[:15]
        for feat, val in top:
            print(f"  {feat:45s} {val:.4f}")
    except Exception as exc:  # SHAP internals vary enough across model types that a hard failure here shouldn't sink the whole run
        print(f"  SHAP computation skipped ({type(exc).__name__}: {exc})")


if __name__ == "__main__":
    main()
