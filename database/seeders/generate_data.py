"""
Synthetic data generator for the Core Banking Data Platform.

Populates all 48 tables with internally-consistent, realistic-looking data —
never real customer data. Deterministic (seeded) so the same run reproduces
the same dataset. Generation order follows FK dependency order: reference
data -> organization -> customer population -> relationships -> transaction
history -> derived lending/deposit/security records.

Run: python generate_data.py
"""
import os
import random
import datetime as dt
from dataclasses import dataclass
import psycopg2
import psycopg2.extras
from faker import Faker

# ---------------------------------------------------------------------------
# Setup
# ---------------------------------------------------------------------------
SEED = 42
random.seed(SEED)
fake_en = Faker("en_US"); fake_en.seed_instance(SEED)

HERE = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(HERE, "..", "docker", ".env")
env = {}
with open(ENV_PATH) as f:
    for line in f:
        line = line.strip()
        if line and "=" in line:
            k, v = line.split("=", 1)
            env[k] = v

conn = psycopg2.connect(
    host="localhost", port=env["POSTGRES_PORT"], user=env["POSTGRES_USER"],
    password=env["POSTGRES_PASSWORD"], dbname=env["POSTGRES_DB"],
)
conn.autocommit = False
cur = conn.cursor()

TODAY = dt.date(2026, 8, 6)
HIST_START = TODAY - dt.timedelta(days=730)   # 2-year transaction horizon

ids = {}  # table -> next id counter
def nid(table):
    ids[table] = ids.get(table, 0) + 1
    return ids[table]

def bulk_insert(table, columns, rows):
    if not rows:
        return
    sql = f"INSERT INTO {table} ({','.join(columns)}) VALUES %s"
    psycopg2.extras.execute_values(cur, sql, rows, page_size=5000)

def fix_sequence(table, pk):
    cur.execute(
        "SELECT setval(pg_get_serial_sequence(%s, %s), COALESCE((SELECT MAX(%s) FROM %s), 1))"
        % ("%s", "%s", pk, table),
        (table, pk),
    )

def rand_date(start, end):
    delta = (end - start).days
    if delta <= 0:
        return start
    return start + dt.timedelta(days=random.randint(0, delta))

def rand_dt(start, end):
    d = rand_date(start, end)
    return dt.datetime.combine(d, dt.time(random.randint(0, 23), random.randint(0, 59), random.randint(0, 59)))

# Age-band weights for [SINGLE, MARRIED, DIVORCED, WIDOWED] — marital status
# has to correlate with age or synthetic data reads as broken (an 18-year-old
# widow is technically possible but shouldn't be a 1-in-4 coin flip). Bands
# are deliberately coarse; the point is plausibility, not demographic
# precision.
_MARITAL_STATUS_BANDS = [
    (21, ["SINGLE", "MARRIED", "DIVORCED", "WIDOWED"], [95, 5, 0, 0]),
    (26, ["SINGLE", "MARRIED", "DIVORCED", "WIDOWED"], [70, 28, 2, 0]),
    (36, ["SINGLE", "MARRIED", "DIVORCED", "WIDOWED"], [25, 65, 8, 2]),
    (51, ["SINGLE", "MARRIED", "DIVORCED", "WIDOWED"], [10, 70, 12, 8]),
    (66, ["SINGLE", "MARRIED", "DIVORCED", "WIDOWED"], [8, 65, 12, 15]),
    (999, ["SINGLE", "MARRIED", "DIVORCED", "WIDOWED"], [5, 45, 10, 40]),
]

def marital_status_for_age(age_years):
    for max_age, choices, weights in _MARITAL_STATUS_BANDS:
        if age_years < max_age:
            return random.choices(choices, weights=weights)[0]
    return "MARRIED"

# Real-world calibration: UCI Statlog German Credit (1,000 real applicants,
# 1994) shows a 30.0% bad-credit rate; UCI "Default of Credit Card Clients"
# (30,000 real Taiwanese accounts, 2005) shows 22.1%. Our loan-outcome
# logic previously used a flat 8% delinquency roll independent of any
# borrower attribute, which produced a ~4.8% observed bad-loan rate in the
# generated book — 5-6x lower than either real dataset, and with no
# correlation between borrower risk factors and outcome at all.
DEFAULT_BASE_RATE = 0.22  # anchored to the larger/more recent real dataset

def default_probability(
    employment_type, monthly_income, requested_amount, tenure_months, age_years,
    *, foir=None, dti=None, previous_default_count=0, max_previous_dpd=0,
    credit_history_months=0, ltv=None,
):
    """Probability this loan becomes delinquent, as a real-world-calibrated
    base rate adjusted by the risk factors the source datasets (and real
    underwriting practice) show correlate with default: employment
    stability, repayment-burden vs. income, borrower age, affordability
    (FOIR/DTI), prior delinquency history, credit-file depth, and secured-
    loan collateral quality. These are directional proxies, not a fitted
    scorecard — the goal is a synthetic book with realistic base rate *and*
    multi-factor feature/outcome correlation to train against, not
    calibrated risk weights. Deliberately probabilistic (a draw against
    this probability, not a threshold rule) — see credit/rules.py's
    decide_application for the *separate*, deterministic approval logic;
    conflating the two would let the ML model simply recover the
    generator's own decision rule instead of learning real risk signal.
    """
    prob = DEFAULT_BASE_RATE

    if employment_type == "UNEMPLOYED":
        prob += 0.25
    elif employment_type in ("SELF_EMPLOYED", "BUSINESS_OWNER"):
        prob += 0.05
    elif employment_type == "RETIRED":
        prob += 0.03
    elif employment_type == "SALARIED":
        prob -= 0.08

    if monthly_income and monthly_income > 0:
        implied_emi = requested_amount / max(tenure_months, 1)
        burden = implied_emi / monthly_income
        if burden > 0.5:
            prob += 0.20
        elif burden > 0.35:
            prob += 0.08
        elif burden < 0.15:
            prob -= 0.06
    else:
        prob += 0.15  # no verifiable income on file is itself a risk signal

    if age_years < 25:
        prob += 0.05
    elif age_years > 65:
        prob += 0.04

    if foir is not None:
        if foir > 0.60:
            prob += 0.15
        elif foir > 0.45:
            prob += 0.06
        elif foir < 0.25:
            prob -= 0.04

    if dti is not None:
        if dti > 0.40:
            prob += 0.08
        elif dti < 0.15:
            prob -= 0.03

    prob += 0.12 * min(previous_default_count, 3)

    if max_previous_dpd >= 90:
        prob += 0.15
    elif max_previous_dpd >= 30:
        prob += 0.06

    if credit_history_months == 0:
        prob += 0.03  # thin file — no track record either way
    elif credit_history_months > 36:
        prob -= 0.03  # established history with no adverse events counted above

    if ltv is not None:
        if ltv > 0.80:
            prob += 0.08
        elif ltv < 0.5:
            prob -= 0.03

    return min(max(prob, 0.02), 0.80)


def income_stability_for(employment_type):
    """A risk *feature*, not a decision — see credit/rules.py and
    default_probability() for where employment_type actually influences
    eligibility/risk; this only labels the income source's regularity for
    the ML feature set. No multi-period income history exists in this
    schema to derive a genuine trend from (each customer has exactly one
    income record), so this is a same-snapshot proxy, not a substitute for
    an income_trend feature — documented as a real limitation, not solved
    by fabricating synthetic income history.
    """
    if employment_type in ("SALARIED", "RETIRED"):
        return "STABLE"
    if employment_type in ("SELF_EMPLOYED", "BUSINESS_OWNER"):
        return "VARIABLE"
    if employment_type == "UNEMPLOYED":
        return "NONE"
    return "UNKNOWN"


print("== Core Banking synthetic data generator ==")
t0 = dt.datetime.now()

INDIAN_FIRST_M = ["Aarav", "Vivaan", "Aditya", "Vihaan", "Arjun", "Sai", "Reyansh", "Ayaan", "Krishna",
                    "Ishaan", "Rahul", "Amit", "Rajesh", "Suresh", "Ramesh", "Vikram", "Anil", "Sanjay",
                    "Deepak", "Manoj", "Mohammed", "Imran", "Faisal", "Arshad", "Zubair", "Gurpreet",
                    "Harpreet", "Jaspreet", "Manpreet", "Venkatesh", "Karthik", "Suriya", "Prakash",
                    "Ganesh", "Murali"]
INDIAN_FIRST_F = ["Saanvi", "Ananya", "Aadhya", "Diya", "Ira", "Myra", "Priya", "Anjali", "Pooja",
                    "Neha", "Kavita", "Sunita", "Rekha", "Meena", "Geeta", "Ayesha", "Zara", "Sana",
                    "Fatima", "Simran", "Jasleen", "Lakshmi", "Divya", "Kavya", "Meera", "Radha", "Swathi"]
INDIAN_SURNAMES = ["Sharma", "Verma", "Gupta", "Kumar", "Singh", "Patel", "Shah", "Mehta", "Joshi",
                     "Agarwal", "Reddy", "Rao", "Naidu", "Iyer", "Nair", "Pillai", "Menon", "Bhat",
                     "Kulkarni", "Deshpande", "Khan", "Ahmed", "Sheikh", "Ansari", "Qureshi",
                     "Chatterjee", "Mukherjee", "Banerjee", "Das", "Ghosh", "Kaur", "Gill", "Sandhu", "Dhillon"]

def gen_name(nationality, gender):
    first = random.choice(INDIAN_FIRST_M if gender == "M" else INDIAN_FIRST_F)
    return f"{first} {random.choice(INDIAN_SURNAMES)}"

# ---------------------------------------------------------------------------
# master.currencies
# ---------------------------------------------------------------------------
CURRENCIES = [
    ("INR", "Indian Rupee", 2),
]
bulk_insert("master.currencies", ["currency_code", "currency_name", "minor_unit", "is_active"],
            [(c, n, m, True) for c, n, m in CURRENCIES])

# ---------------------------------------------------------------------------
# master.countries  (is_high_risk_jurisdiction: illustrative demo flag only,
# limited to jurisdictions under well-documented, longstanding international
# sanctions regimes — not a live compliance assessment)
# ---------------------------------------------------------------------------
COUNTRIES = [
    ("IND", "India", "SOUTH_ASIA", "INR", False),
]
bulk_insert("master.countries", ["country_code", "country_name", "region", "currency_code", "is_high_risk_jurisdiction"],
            [(c, n, r, cur_, hr) for c, n, r, cur_, hr in COUNTRIES])

# India-only for now — every customer is an Indian national.
CUSTOMER_NATIONALITIES = ["IND"]

# ---------------------------------------------------------------------------
# master.holiday_calendar (India, 3 years)
# ---------------------------------------------------------------------------
HOLIDAY_NAMES = ["Republic Day", "Independence Day", "Gandhi Jayanti", "Diwali", "Holi",
                  "Dussehra", "Eid al-Fitr", "Good Friday", "Christmas", "Guru Nanak Jayanti"]
holiday_rows = []
seen_holidays = set()
for country in ["IND"]:
    for year in range(2024, 2027):
        base = dt.date(year, 1, 1)
        added = 0
        attempts = 0
        while added < 9 and attempts < 50:
            attempts += 1
            d = rand_date(base, dt.date(year, 12, 31))
            if (country, d) in seen_holidays:
                continue
            seen_holidays.add((country, d))
            holiday_rows.append((country, d, random.choice(HOLIDAY_NAMES), True))
            added += 1
bulk_insert("master.holiday_calendar", ["country_code", "holiday_date", "holiday_name", "is_bank_holiday"],
            holiday_rows)

# ---------------------------------------------------------------------------
# master.exchange_rates — left empty for now: single-currency (INR) domestic
# bank, no cross-currency products in this dataset yet.
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# master.interest_rate_index (monthly, 3 years)
# ---------------------------------------------------------------------------
INDEX_NAMES = ["BASE_LENDING_RATE", "DEPOSIT_REF_RATE", "MIBOR_3M_PROXY", "MORTGAGE_REF_RATE"]
idx_rows = []
for name in INDEX_NAMES:
    val = random.uniform(2.0, 6.0)
    d = dt.date(2024, 1, 1)
    while d <= TODAY:
        val = max(0.5, val + random.uniform(-0.15, 0.15))
        idx_rows.append((name, d, round(val, 4)))
        d = (d.replace(day=1) + dt.timedelta(days=32)).replace(day=1)
bulk_insert("master.interest_rate_index", ["index_name", "effective_date", "rate_value"], idx_rows)

# ---------------------------------------------------------------------------
# master.products
# ---------------------------------------------------------------------------
PRODUCTS = [
    ("SAV_STD", "Standard Savings Account", "DEPOSIT", "INR", "VARIABLE", 3.0, 0),
    ("SAV_PREMIUM", "Premium Savings Account", "DEPOSIT", "INR", "VARIABLE", 3.5, 25000),
    ("SAV_SALARY", "Salary Savings Account", "DEPOSIT", "INR", "VARIABLE", 3.0, 0),
    ("CUR_STD", "Standard Current Account", "DEPOSIT", "INR", "FIXED", 0.0, 10000),
    ("CUR_BUSINESS", "Business Current Account", "DEPOSIT", "INR", "FIXED", 0.0, 25000),
    ("TD_3M", "Fixed Deposit - 3 Month", "DEPOSIT", "INR", "FIXED", 6.5, 5000),
    ("TD_6M", "Fixed Deposit - 6 Month", "DEPOSIT", "INR", "FIXED", 6.8, 5000),
    ("TD_12M", "Fixed Deposit - 12 Month", "DEPOSIT", "INR", "FIXED", 7.1, 5000),
    ("TD_24M", "Fixed Deposit - 24 Month", "DEPOSIT", "INR", "FIXED", 7.25, 10000),
    ("PERSONAL_LOAN", "Personal Loan", "LOAN", "INR", "FIXED", 11.5, None),
    ("HOME_LOAN", "Home Loan", "LOAN", "INR", "VARIABLE", 8.6, None),
    ("AUTO_LOAN", "Auto Loan", "LOAN", "INR", "FIXED", 9.25, None),
    ("EDUCATION_LOAN", "Education Loan", "LOAN", "INR", "FIXED", 9.5, None),
    ("SME_LOAN", "SME Business Loan", "LOAN", "INR", "VARIABLE", 10.75, None),
    ("CLASSIC_DEBIT", "Classic Debit Card", "CARD", "INR", None, None, None),
    ("GOLD_DEBIT", "Gold Debit Card", "CARD", "INR", None, None, None),
    ("CLASSIC_CREDIT", "Classic Credit Card", "CARD", "INR", None, None, None),
    ("GOLD_CREDIT", "Gold Credit Card", "CARD", "INR", None, None, None),
    ("PLATINUM_CREDIT", "Platinum Credit Card", "CARD", "INR", None, None, None),
]
product_id_of = {}
rows = []
for code, name, cat, ccy, rtype, rate, minbal in PRODUCTS:
    pid = nid("products")
    product_id_of[code] = pid
    rows.append((pid, code, name, cat, ccy, rtype, rate, minbal, True,
                 dt.date(2020, 1, 1), None))
bulk_insert("master.products",
            ["product_id", "product_code", "product_name", "product_category", "currency_code",
             "interest_rate_type", "base_interest_rate", "min_balance", "is_active", "effective_from", "effective_to"],
            rows)
DEPOSIT_PRODUCTS = [c for c, *_ in PRODUCTS if _[1] == "DEPOSIT"] if False else \
    [c for c, n, cat, *_ in PRODUCTS if cat == "DEPOSIT"]
TD_PRODUCTS = [c for c in DEPOSIT_PRODUCTS if c.startswith("TD_")]
TXN_DEPOSIT_PRODUCTS = [c for c in DEPOSIT_PRODUCTS if not c.startswith("TD_")]
LOAN_PRODUCTS = [c for c, n, cat, *_ in PRODUCTS if cat == "LOAN"]
CARD_PRODUCTS = [c for c, n, cat, *_ in PRODUCTS if cat == "CARD"]

# ---------------------------------------------------------------------------
# master.sanctions_watchlist (synthetic names only)
# ---------------------------------------------------------------------------
wl_rows = []
for _ in range(600):
    wid = nid("watchlist")
    is_org = random.random() < 0.25
    name = fake_en.company() if is_org else fake_en.name()
    wl_rows.append((wid, random.choice(["OFAC_CONSOLIDATED", "UN_SANCTIONS", "LOCAL_REGULATOR_LIST"]),
                     name, "ORGANIZATION" if is_org else "INDIVIDUAL",
                     None if is_org else fake_en.date_of_birth(minimum_age=25, maximum_age=80),
                     random.choice([c for c, *_ in COUNTRIES]),
                     rand_date(dt.date(2015, 1, 1), TODAY), True))
bulk_insert("master.sanctions_watchlist",
            ["watchlist_entry_id", "list_source", "entity_name", "entity_type", "date_of_birth",
             "nationality", "listed_at", "is_active"], wl_rows)

# ---------------------------------------------------------------------------
# master.economic_indicators (weekly, 2 years)
# ---------------------------------------------------------------------------
IND_TYPES = ["OIL_PRICE_BRENT", "CPI_INFLATION", "FX_RESERVES", "TEMPERATURE_MUMBAI", "PMI_INDEX", "MONSOON_RAINFALL_INDEX"]
eco_rows = []
d = HIST_START
base_vals = {t: random.uniform(20, 100) for t in IND_TYPES}
while d <= TODAY:
    for t in IND_TYPES:
        base_vals[t] = max(1, base_vals[t] + random.uniform(-2, 2))
        eco_rows.append((t, d, "IND" if t in ("TEMPERATURE_MUMBAI", "MONSOON_RAINFALL_INDEX") else None, round(base_vals[t], 4),
                          "USD" if "OIL" in t else ("PCT" if "CPI" in t or "PMI" in t else "UNIT")))
    d += dt.timedelta(days=7)
bulk_insert("master.economic_indicators", ["indicator_type", "observation_date", "region_or_country", "value", "unit"], eco_rows)

conn.commit()
print(f"[{dt.datetime.now()-t0}] master schema loaded")

# ---------------------------------------------------------------------------
# core.branches / core.atms / core.employees
# ---------------------------------------------------------------------------
BRANCH_CITIES = [
    ("Mumbai", "Maharashtra", "IND"), ("Delhi", "Delhi", "IND"),
    ("Bangalore", "Karnataka", "IND"), ("Chennai", "Tamil Nadu", "IND"),
    ("Kolkata", "West Bengal", "IND"), ("Hyderabad", "Telangana", "IND"),
    ("Pune", "Maharashtra", "IND"), ("Ahmedabad", "Gujarat", "IND"),
    ("Jaipur", "Rajasthan", "IND"), ("Lucknow", "Uttar Pradesh", "IND"),
    ("Chandigarh", "Chandigarh", "IND"), ("Kochi", "Kerala", "IND"),
    ("Indore", "Madhya Pradesh", "IND"), ("Bhubaneswar", "Odisha", "IND"),
]
branch_id_of = {}
branch_rows = []
for i, (city, state, country) in enumerate(BRANCH_CITIES, start=1):
    bid = nid("branches")
    code = f"BR-{bid:03d}"
    branch_id_of[code] = bid
    branch_rows.append((bid, code, f"{city} Main Branch", country, city, state,
                         rand_date(dt.date(2005, 1, 1), dt.date(2020, 1, 1)), "ACTIVE"))
bulk_insert("core.branches", ["branch_id", "branch_code", "branch_name", "country_code", "city", "state",
                               "opened_date", "branch_status"], branch_rows)
branch_ids = list(range(1, len(BRANCH_CITIES) + 1))

atm_rows = []
for bid in branch_ids:
    for _ in range(random.randint(1, 4)):
        aid = nid("atms")
        atm_rows.append((aid, f"ATM-{aid:04d}", bid, fake_en.street_name(),
                          random.choices(["ONSITE", "OFFSITE"], weights=[60, 40])[0],
                          rand_date(dt.date(2010, 1, 1), dt.date(2023, 1, 1)), "ACTIVE"))
bulk_insert("core.atms", ["atm_id", "atm_code", "branch_id", "location_description", "atm_type",
                           "installed_date", "atm_status"], atm_rows)
atm_ids_by_branch = {}
for aid, code, bid, *_ in atm_rows:
    atm_ids_by_branch.setdefault(bid, []).append(aid)

DESIGNATIONS = ["Teller", "Customer Service Officer", "Relationship Manager", "Branch Manager",
                 "Compliance Officer", "Credit Analyst", "Operations Officer"]
DEPARTMENTS = {"Teller": "RETAIL_BANKING", "Customer Service Officer": "RETAIL_BANKING",
               "Relationship Manager": "RETAIL_BANKING", "Branch Manager": "MANAGEMENT",
               "Compliance Officer": "COMPLIANCE", "Credit Analyst": "CREDIT", "Operations Officer": "OPERATIONS"}
employee_rows = []
for bid in branch_ids:
    n = random.randint(5, 9)
    designations = ["Branch Manager"] + random.choices(
        [d for d in DESIGNATIONS if d != "Branch Manager"], k=n - 1)
    for desig in designations:
        eid = nid("employees")
        emp_gender = random.choice(["M", "F"])
        emp_name = f"{random.choice(INDIAN_FIRST_M if emp_gender == 'M' else INDIAN_FIRST_F)} {random.choice(INDIAN_SURNAMES)}"
        employee_rows.append((eid, f"EMP-{eid:05d}", bid, emp_name, desig, DEPARTMENTS[desig],
                               "ACTIVE", rand_date(dt.date(2008, 1, 1), dt.date(2025, 1, 1))))
bulk_insert("core.employees", ["employee_id", "employee_number", "branch_id", "full_name", "designation",
                                "department", "employment_status", "hired_at"], employee_rows)
employee_ids = [r[0] for r in employee_rows]
compliance_employee_ids = [r[0] for r in employee_rows if r[4] == "Compliance Officer"]
credit_employee_ids = [r[0] for r in employee_rows if r[4] == "Credit Analyst"]

conn.commit()
print(f"[{dt.datetime.now()-t0}] org structure loaded: {len(branch_rows)} branches, {len(atm_rows)} ATMs, {len(employee_rows)} employees")

# ---------------------------------------------------------------------------
# core.customers + satellite tables
# ---------------------------------------------------------------------------
OCCUPATIONS = [
    ("Software Engineer", "TECHNOLOGY", 40000, 150000), ("Physician", "HEALTHCARE", 80000, 300000),
    ("Teacher", "EDUCATION", 25000, 60000), ("Accountant", "FINANCE", 30000, 80000),
    ("Civil Engineer", "CONSTRUCTION", 35000, 100000), ("Government Employee", "GOVERNMENT", 30000, 80000),
    ("Sales Executive", "RETAIL", 20000, 50000), ("Nurse", "HEALTHCARE", 25000, 55000),
    ("Driver", "TRANSPORT", 12000, 25000), ("Bank Officer", "FINANCE", 30000, 70000),
    ("Marketing Manager", "RETAIL", 45000, 110000), ("Operations Supervisor", "LOGISTICS", 28000, 65000),
]
EMPLOYERS = ["Tata Consultancy Services", "Infosys", "Wipro", "HDFC Bank", "ICICI Bank",
              "Reliance Industries", "Larsen & Toubro", "Mahindra Group", "State Bank of India",
              "Bajaj Finance", "Municipal Corporation", "Government of India", "Apollo Hospitals",
              "Adani Enterprises", "Independent Consultancy", "Family Business"]

customer_id_of_code = {}
cust_rows, addr_rows, contact_rows, empl_rows, income_rows, doc_rows, kyc_rows, risk_rows = ([] for _ in range(8))
CUST_COUNT = 1500
for _ in range(CUST_COUNT):
    cid = nid("customers")
    is_entity = random.random() < 0.10
    nationality = random.choice(CUSTOMER_NATIONALITIES)
    gender = random.choice(["M", "F"])
    branch_id = random.choice(branch_ids)
    onboarded_at = rand_dt(dt.date(2018, 1, 1), TODAY)
    status = random.choices(["ACTIVE", "DORMANT", "CLOSED", "DECEASED"], weights=[90, 5, 4, 1])[0]

    if is_entity:
        name = f"{random.choice(INDIAN_SURNAMES)} {random.choice(['Trading Co.', 'Enterprises', 'Pvt. Ltd.', 'LLP', '& Sons'])}"
        dob, inc_date = None, rand_date(dt.date(2000, 1, 1), dt.date(2023, 1, 1))
        ctype = "ENTITY"
    else:
        name = gen_name(nationality, gender)
        dob = fake_en.date_of_birth(minimum_age=18, maximum_age=82)
        inc_date = None
        ctype = "INDIVIDUAL"

    customer_number = f"CUS-{cid:07d}"
    customer_id_of_code[customer_number] = cid
    marital_status = None if is_entity else marital_status_for_age((TODAY - dob).days / 365.25)
    cust_rows.append((cid, customer_number, ctype, name, dob, inc_date, nationality,
                       None if is_entity else gender, marital_status,
                       status, branch_id, onboarded_at, onboarded_at))

    # address
    aid = nid("addresses")
    city, state, _ = random.choice(BRANCH_CITIES)
    addr_rows.append((aid, cid, "RESIDENTIAL", f"{random.randint(100,999)} {random.choice(['MG Road','Nehru Nagar','Gandhi Marg','Church Street','Park Street','Ring Road','Station Road','Civil Lines'])}", None,
                       city, state, f"{random.randint(100000,699999)}", "IND",
                       True, rand_date(dt.date(2015, 1, 1), onboarded_at.date()), None))

    # contacts
    contact_rows.append((nid("contacts"), cid, "MOBILE", f"+91 {random.choice('6789')}{random.randint(1000,9999)} {random.randint(10000,99999)}",
                          random.random() < 0.92, True, onboarded_at))
    contact_rows.append((nid("contacts"), cid, "EMAIL", f"{name.lower().replace(' ', '.').replace(chr(39), '')}{cid}@example-mail.com",
                          random.random() < 0.85, False, onboarded_at))

    if not is_entity:
        etype = random.choices(["SALARIED", "SELF_EMPLOYED", "BUSINESS_OWNER", "RETIRED", "UNEMPLOYED"],
                                 weights=[68, 12, 8, 9, 3])[0]
        occ, sector, lo, hi = random.choice(OCCUPATIONS)
        start = rand_date(dt.date(2005, 1, 1), max(dt.date(2005,1,1), onboarded_at.date() - dt.timedelta(days=30)))
        empl_rows.append((nid("employment"), cid, random.choice(EMPLOYERS) if etype in ("SALARIED", "BUSINESS_OWNER") else None,
                           occ if etype not in ("RETIRED", "UNEMPLOYED") else etype.title(), etype, sector,
                           start, None if random.random() < 0.85 else rand_date(start, TODAY)))
        base_income = 0 if etype == "UNEMPLOYED" else random.uniform(lo, hi) * (0.6 if etype == "RETIRED" else 1.0)
        if base_income > 0:
            income_rows.append((nid("income"), cid, "SALARY" if etype == "SALARIED" else
                                 ("PENSION" if etype == "RETIRED" else "BUSINESS"),
                                 round(base_income, 2), "INR", "MONTHLY", onboarded_at.date(),
                                 random.choices(["VERIFIED", "UNVERIFIED"], weights=[75, 25])[0],
                                 random.choice(["PAYSLIP", "BANK_STATEMENT", "TAX_RETURN"])))
    else:
        income_rows.append((nid("income"), cid, "BUSINESS", round(random.uniform(1000000, 20000000), 2),
                             "INR", "ANNUAL", onboarded_at.date(), "VERIFIED", "TAX_RETURN"))

    # documents
    verifier = random.choice(employee_ids)
    doc_rows.append((nid("documents"), cid, "PASSPORT", f"P{random.randint(10000000,99999999)}", nationality,
                      rand_date(dt.date(2015,1,1), dt.date(2023,1,1)), rand_date(dt.date(2026,1,1), dt.date(2033,1,1)),
                      f"docstore://passport/{cid}", onboarded_at, verifier))
    doc_rows.append((nid("documents"), cid, "NATIONAL_ID",
                      f"{random.randint(100000000000,999999999999)}", "IND",
                      rand_date(dt.date(2018,1,1), dt.date(2024,1,1)), None,
                      f"docstore://id/{cid}", onboarded_at, verifier))
    doc_rows.append((nid("documents"), cid, "PAN_CARD", f"{''.join(random.choices('ABCDEFGHIJKLMNOPQRSTUVWXYZ', k=5))}{random.randint(1000,9999)}{random.choice('ABCDEFGHIJKLMNOPQRSTUVWXYZ')}",
                      "IND", rand_date(dt.date(2015,1,1), dt.date(2022,1,1)), None, f"docstore://pan/{cid}", onboarded_at, verifier))
    if random.random() < 0.6:
        doc_rows.append((nid("documents"), cid, "PROOF_OF_ADDRESS", None, "IND",
                          rand_date(dt.date(2024,1,1), TODAY), None, f"docstore://poa/{cid}", onboarded_at, verifier))

    # KYC — kyc_status is deliberately not always VERIFIED: a small share
    # of customers have a review still pending, so the credit generator's
    # "KYC not verified -> REFER" rule (see database/seeders/credit/rules.py)
    # has real cases to act on instead of a rule that can never fire.
    is_pep = random.random() < 0.004
    kyc_level = "ENHANCED" if is_pep else random.choices(["BASIC", "STANDARD"], weights=[30, 70])[0]
    kyc_status = random.choices(["VERIFIED", "PENDING"], weights=[95, 5])[0]
    kyc_rows.append((nid("kyc"), cid, kyc_level, kyc_status, is_pep,
                      random.choice(["DOMESTIC", "FOREIGN"]) if is_pep else None,
                      "Employment income" if not is_entity else "Business operating revenue",
                      "Accumulated salary savings" if not is_entity else "Retained business earnings",
                      onboarded_at, (onboarded_at + dt.timedelta(days=365 if kyc_level == "ENHANCED" else 730 * 3)).date(),
                      random.choice(compliance_employee_ids) if compliance_employee_ids else random.choice(employee_ids)))

    # risk profile
    risk_cat = "HIGH" if is_pep else random.choices(["LOW", "MEDIUM", "HIGH"], weights=[80, 17, 3])[0]
    basis = "PEP status" if is_pep else ("Standard KYC profile" if risk_cat == "LOW" else "Elevated transaction pattern under periodic review")
    risk_rows.append((nid("risk_profile"), cid, risk_cat, basis,
                       random.choice(compliance_employee_ids) if compliance_employee_ids else random.choice(employee_ids),
                       onboarded_at, (onboarded_at + dt.timedelta(days=365)).date()))

bulk_insert("core.customers",
            ["customer_id", "customer_number", "customer_type", "full_legal_name", "date_of_birth",
             "incorporation_date", "nationality", "gender", "marital_status", "customer_status",
             "onboarding_branch_id", "onboarded_at", "updated_at"], cust_rows)
bulk_insert("core.customer_addresses",
            ["address_id", "customer_id", "address_type", "line1", "line2", "city", "state", "postal_code",
             "country_code", "is_primary", "valid_from", "valid_to"], addr_rows)
bulk_insert("core.customer_contacts",
            ["contact_id", "customer_id", "contact_type", "contact_value", "is_verified", "is_primary", "created_at"],
            contact_rows)
bulk_insert("core.customer_employment",
            ["employment_id", "customer_id", "employer_name", "occupation", "employment_type", "employer_sector",
             "employment_start_date", "employment_end_date"], empl_rows)
bulk_insert("core.customer_income",
            ["income_id", "customer_id", "income_type", "declared_amount", "currency_code", "frequency",
             "declared_at", "verification_status", "verification_source"], income_rows)
bulk_insert("core.customer_documents",
            ["document_id", "customer_id", "document_type", "document_number", "issuing_country", "issue_date",
             "expiry_date", "storage_reference", "verified_at", "verified_by"], doc_rows)
bulk_insert("core.customer_kyc",
            ["kyc_id", "customer_id", "kyc_level", "kyc_status", "is_pep", "pep_category", "source_of_funds",
             "source_of_wealth", "kyc_completed_at", "next_review_due", "reviewed_by"], kyc_rows)
bulk_insert("core.customer_risk_profile",
            ["risk_profile_id", "customer_id", "risk_category", "classification_basis", "assigned_by",
             "assigned_at", "next_review_date"], risk_rows)

conn.commit()
active_customers = [r[0] for r in cust_rows if r[9] in ("ACTIVE", "DORMANT")]
pep_customer_ids = [r[1] for r in kyc_rows if r[4]]
print(f"[{dt.datetime.now()-t0}] {len(cust_rows)} customers + satellite tables loaded ({len(pep_customer_ids)} PEP)")

# ---------------------------------------------------------------------------
# security.watchlist_screenings — generated here (moved ahead of its
# original position, right after accounts/security) rather than after the
# lending section, because the credit generator's sanctions hard rule
# needs each customer's screening disposition available before any loan
# decision is made. A confirmed match is rare and always resolved
# (compliance would never leave a real hit open); a genuine potential
# match is sometimes left unresolved (disposition NULL) — those are the
# cases the "unresolved match -> REFER" rule exists for. Sanctions status
# is treated as a stable customer attribute for decision purposes (not
# re-screened per application), same as KYC/is_pep below.
# ---------------------------------------------------------------------------
screening_rows = []
watchlist_ids = [r[0] for r in wl_rows]
for cid, customer_number, ctype, name, dob, inc_date, nationality, gender, marital, status, bid, onboarded_at, _ in cust_rows:
    is_pep = cid in pep_customer_ids
    match = random.random() < (0.06 if is_pep else 0.012)
    wl_hit = random.choice(watchlist_ids) if match else None
    disposition = None
    reviewer = random.choice(compliance_employee_ids) if compliance_employee_ids else random.choice(employee_ids)
    reviewed_at = None
    if match:
        roll = random.random()
        if is_pep and roll < 0.15:
            disposition = "CONFIRMED_MATCH"
            reviewed_at = onboarded_at + dt.timedelta(days=random.randint(1, 5))
        elif roll < 0.85:
            disposition = "FALSE_POSITIVE"
            reviewed_at = onboarded_at + dt.timedelta(days=random.randint(1, 5))
        # else: left unresolved — disposition/reviewed_at stay None,
        # representing a compliance case still under review.
    screening_rows.append((nid("screenings"), cid, wl_hit, onboarded_at, match, disposition,
                            reviewer if disposition is not None else None, reviewed_at))
    if is_pep or random.random() < 0.12:
        rescreen_at = rand_dt(onboarded_at.date(), TODAY)
        match2 = random.random() < 0.02
        screening_rows.append((nid("screenings"), cid, random.choice(watchlist_ids) if match2 else None,
                                rescreen_at, match2, "FALSE_POSITIVE" if match2 else None,
                                reviewer if match2 else None, rescreen_at + dt.timedelta(days=1) if match2 else None))
bulk_insert("security.watchlist_screenings",
            ["screening_id", "customer_id", "watchlist_entry_id", "screened_at", "match_found", "disposition",
             "reviewed_by", "reviewed_at"], screening_rows)
conn.commit()

# Worst-status-wins per customer: CONFIRMED_MATCH > unresolved > clear.
# None here means "no sanctions concern" to the credit generator.
sanctions_disposition_by_customer = {}
for _, cid, _wl, _dt_, match_found, disposition, *_rest in screening_rows:
    if not match_found:
        continue
    current = sanctions_disposition_by_customer.get(cid)
    if current == "CONFIRMED_MATCH":
        continue
    if disposition == "CONFIRMED_MATCH":
        sanctions_disposition_by_customer[cid] = "CONFIRMED_MATCH"
    elif disposition is None:
        sanctions_disposition_by_customer[cid] = "UNRESOLVED"
    # FALSE_POSITIVE: no concern, leave unset unless a worse status already recorded

kyc_status_by_customer = {row[1]: row[3] for row in kyc_rows}
incorporation_date_by_customer = {r[0]: r[5] for r in cust_rows if r[2] == "ENTITY"}
# ~40% of customers never got a PROOF_OF_ADDRESS row (see the customer
# generation loop's `if random.random() < 0.6:` above) — real, existing
# variance in the data, not fabricated for this check. Used by the
# required-documents hard rule below instead of a synthetic flag.
has_proof_of_address_by_customer = {cid: False for cid in customer_id_of_code.values()}
for _doc_row in doc_rows:
    if _doc_row[2] == "PROOF_OF_ADDRESS":
        has_proof_of_address_by_customer[_doc_row[1]] = True
print(f"[{dt.datetime.now()-t0}] {len(screening_rows)} watchlist screenings loaded "
      f"({len(sanctions_disposition_by_customer)} customers with an open sanctions concern)")

# ---------------------------------------------------------------------------
# core.accounts / core.beneficiaries / core.cards
# ---------------------------------------------------------------------------
account_rows = []
accounts_by_customer = {}
account_currency = {}
account_product = {}
account_opened = {}
account_status = {}

for cid, customer_number, ctype, name, dob, inc_date, nationality, gender, marital, status, bid, onboarded_at, _ in cust_rows:
    accs = []
    primary_product = "CUR_BUSINESS" if ctype == "ENTITY" else random.choices(["SAV_STD", "CUR_STD"], weights=[55, 45])[0]
    opened = onboarded_at
    for product_code in [primary_product]:
        aid = nid("accounts")
        acc_status = "CLOSED" if status == "CLOSED" else ("FROZEN" if random.random() < 0.01 else "ACTIVE")
        ccy = dict((c, cc) for c, n, cat, cc, *_ in PRODUCTS)[product_code]
        account_rows.append((aid, f"ACC-{aid:07d}", cid, product_id_of[product_code], bid, ccy, acc_status,
                              0, 0, 0, opened, None if acc_status != "CLOSED" else rand_dt(opened.date(), TODAY)))
        accs.append(aid)
        account_currency[aid] = ccy; account_product[aid] = product_code
        account_opened[aid] = opened; account_status[aid] = acc_status

    if random.random() < 0.35 and status != "CLOSED":
        extra = random.choice(TD_PRODUCTS + ["SAV_PREMIUM", "SAV_SALARY"])
        aid = nid("accounts")
        ccy = dict((c, cc) for c, n, cat, cc, *_ in PRODUCTS)[extra]
        opened2 = rand_dt(opened.date(), TODAY)
        account_rows.append((aid, f"ACC-{aid:07d}", cid, product_id_of[extra], bid, ccy, "ACTIVE",
                              0, 0, 0, opened2, None))
        accs.append(aid)
        account_currency[aid] = ccy; account_product[aid] = extra
        account_opened[aid] = opened2; account_status[aid] = "ACTIVE"

    accounts_by_customer[cid] = accs

bulk_insert("core.accounts",
            ["account_id", "account_number", "customer_id", "product_id", "branch_id", "currency_code",
             "account_status", "ledger_balance", "available_balance", "hold_amount", "opened_at", "closed_at"],
            account_rows)

INDIAN_BANKS = ["State Bank of India", "HDFC Bank", "ICICI Bank", "Axis Bank", "Punjab National Bank",
                 "Bank of Baroda", "Kotak Mahindra Bank", "Canara Bank", "Union Bank of India", "IDFC First Bank"]
beneficiary_rows = []
for cid in customer_id_of_code.values():
    for _ in range(random.randint(0, 4)):
        bnid = nid("beneficiaries")
        gender_b = random.choice(["M", "F"])
        beneficiary_rows.append((bnid, cid, gen_name("IND", gender_b), f"{random.randint(10**11,10**12-1)}",
                                  random.choice(INDIAN_BANKS), "IND",
                                  random.choice(["FAMILY", "FRIEND", "BUSINESS", "SELF", "OTHER"]),
                                  rand_dt(dt.date(2019, 1, 1), TODAY), random.random() < 0.95))
bulk_insert("core.beneficiaries",
            ["beneficiary_id", "customer_id", "beneficiary_name", "beneficiary_account_number",
             "beneficiary_bank_name", "beneficiary_bank_country", "relationship", "registered_at", "is_active"],
            beneficiary_rows)

card_rows = []
cards_by_account = {}
for aid, accnum, cid, pid, bid, ccy, acc_status, *_ in account_rows:
    if account_product[aid] in TXN_DEPOSIT_PRODUCTS and random.random() < 0.8 and acc_status == "ACTIVE":
        cardid = nid("cards")
        ctype_ = "DEBIT"
        network = random.choice(["VISA", "MASTERCARD", "MADA"])
        issued = account_opened[aid]
        card_rows.append((cardid, f"**** **** **** {random.randint(1000,9999)}", aid, ctype_, network,
                           issued, (issued + dt.timedelta(days=365 * 4)).date(),
                           random.choices(["ACTIVE", "BLOCKED"], weights=[96, 4])[0]))
        cards_by_account.setdefault(aid, []).append(cardid)
    if account_product[aid] == "CUR_STD" and random.random() < 0.15:
        cardid = nid("cards")
        network = random.choice(["VISA", "MASTERCARD"])
        issued = account_opened[aid]
        card_rows.append((cardid, f"**** **** **** {random.randint(1000,9999)}", aid, "CREDIT", network,
                           issued, (issued + dt.timedelta(days=365 * 3)).date(), "ACTIVE"))
        cards_by_account.setdefault(aid, []).append(cardid)
bulk_insert("core.cards",
            ["card_id", "card_number_masked", "account_id", "card_type", "card_network", "issued_at",
             "expiry_date", "card_status"], card_rows)

conn.commit()
print(f"[{dt.datetime.now()-t0}] {len(account_rows)} accounts, {len(beneficiary_rows)} beneficiaries, {len(card_rows)} cards loaded")

# ---------------------------------------------------------------------------
# security.registered_devices
# ---------------------------------------------------------------------------
device_rows = []
devices_by_customer = {}
for cid in customer_id_of_code.values():
    for _ in range(random.randint(1, 3)):
        did = nid("devices")
        first_seen = rand_dt(dt.date(2019, 1, 1), TODAY)
        device_rows.append((did, cid, fake_en.sha256()[:32], random.choices(["MOBILE", "DESKTOP", "TABLET"], weights=[70, 25, 5])[0],
                             random.choice(["iOS 17", "Android 14", "Windows 11", "macOS Sonoma"]),
                             first_seen, rand_dt(first_seen.date(), TODAY), random.random() < 0.8))
        devices_by_customer.setdefault(cid, []).append(did)
bulk_insert("security.registered_devices",
            ["device_id", "customer_id", "device_fingerprint", "device_type", "os_name", "first_seen_at",
             "last_seen_at", "is_trusted"], device_rows)

conn.commit()
print(f"[{dt.datetime.now()-t0}] {len(device_rows)} registered devices loaded")

# ---------------------------------------------------------------------------
# payments.transaction_types / payments.channels
# ---------------------------------------------------------------------------
TRANSACTION_TYPES = [
    ("DEPOSIT", "Cash or transfer deposit into account", "CREDIT"),
    ("WITHDRAWAL", "Cash withdrawal from account", "DEBIT"),
    ("TRANSFER_OUT", "Outgoing transfer to another account", "DEBIT"),
    ("TRANSFER_IN", "Incoming transfer from another account", "CREDIT"),
    ("FEE", "Service or maintenance fee", "DEBIT"),
    ("INTEREST", "Interest credited to account", "CREDIT"),
    ("CARD_PURCHASE", "Point-of-sale card purchase", "DEBIT"),
    ("LOAN_DISBURSEMENT", "Loan principal disbursed to account", "CREDIT"),
    ("LOAN_REPAYMENT", "Loan installment repayment", "DEBIT"),
]
bulk_insert("payments.transaction_types", ["transaction_type_code", "description", "direction"], TRANSACTION_TYPES)

CHANNELS = [
    ("BRANCH", "In-branch teller transaction"), ("ATM", "Automated teller machine"),
    ("MOBILE", "Mobile banking app"), ("ONLINE", "Internet banking"),
    ("POS", "Point-of-sale terminal"), ("CALL_CENTER", "Phone banking / call center"),
]
bulk_insert("payments.channels", ["channel_code", "description"], CHANNELS)

# ---------------------------------------------------------------------------
# general_ledger.chart_of_accounts / gl_mapping
# ---------------------------------------------------------------------------
GL = [
    ("1000", "Cash and Balances with Central Bank", "ASSET", None, "D"),
    ("1200", "Loans and Advances to Customers", "ASSET", None, "D"),
    ("1210", "Personal Finance Receivable", "ASSET", "1200", "D"),
    ("1220", "Home Finance Receivable", "ASSET", "1200", "D"),
    ("1230", "Auto Finance Receivable", "ASSET", "1200", "D"),
    ("1240", "SME Finance Receivable", "ASSET", "1200", "D"),
    ("1250", "Education Finance Receivable", "ASSET", "1200", "D"),
    ("2000", "Customer Deposits", "LIABILITY", None, "C"),
    ("2100", "Savings Deposits", "LIABILITY", "2000", "C"),
    ("2200", "Current Deposits", "LIABILITY", "2000", "C"),
    ("2300", "Term Deposits", "LIABILITY", "2000", "C"),
    ("2400", "Other Liabilities", "LIABILITY", None, "C"),
    ("3000", "Share Capital", "EQUITY", None, "C"),
    ("3100", "Retained Earnings", "EQUITY", None, "C"),
    ("4000", "Interest Income", "INCOME", None, "C"),
    ("4100", "Interest Income - Financing", "INCOME", "4000", "C"),
    ("4200", "Fee and Commission Income", "INCOME", None, "C"),
    ("4300", "FX Income", "INCOME", None, "C"),
    ("5000", "Interest Expense", "EXPENSE", None, "D"),
    ("5100", "Interest Expense - Deposits", "EXPENSE", "5000", "D"),
    ("5200", "Operating Expense", "EXPENSE", None, "D"),
    ("5300", "Provision for Financing Losses", "EXPENSE", None, "D"),
]
gl_id_of = {}
gl_rows = []
for code, name, cls, parent_code, normal in GL:
    gid = nid("gl")
    gl_id_of[code] = gid
    gl_rows.append((gid, code, name, cls, gl_id_of.get(parent_code), normal))
bulk_insert("general_ledger.chart_of_accounts",
            ["gl_account_id", "gl_code", "gl_name", "account_class", "parent_gl_account_id", "normal_balance"], gl_rows)

# transaction_type -> (debit_gl_code, credit_gl_code); account_id is attached at posting time
GL_MAP = {
    "DEPOSIT":           ("1000", "2100"),
    "WITHDRAWAL":        ("2100", "1000"),
    "TRANSFER_OUT":      ("2100", "2100"),
    "TRANSFER_IN":       ("2100", "2100"),
    "FEE":               ("2100", "4200"),
    "INTEREST":          ("5100", "2100"),
    "CARD_PURCHASE":     ("2100", "1000"),
    "LOAN_DISBURSEMENT": ("1210", "2100"),
    "LOAN_REPAYMENT":    ("2100", "1210"),
}
gl_map_rows = []
for ttype, (dgl, cgl) in GL_MAP.items():
    gl_map_rows.append((nid("gl_mapping"), ttype, None, gl_id_of[dgl], gl_id_of[cgl]))
bulk_insert("general_ledger.gl_mapping",
            ["mapping_id", "transaction_type_code", "product_id", "debit_gl_account_id", "credit_gl_account_id"],
            gl_map_rows)

conn.commit()
print(f"[{dt.datetime.now()-t0}] lookups + chart of accounts loaded")

# ---------------------------------------------------------------------------
# Journal helper — shared by regular transaction history and loan postings
# ---------------------------------------------------------------------------
def customer_gl_code(aid):
    p = account_product[aid]
    if p.startswith("TD_"):
        return "2300"
    if p.startswith("CUR"):
        return "2200"
    return "2100"

def journal_for(ttype, aid, counterparty_aid=None):
    cgl = customer_gl_code(aid)
    if ttype == "DEPOSIT":
        return [("1000", "D", None), (cgl, "C", aid)]
    if ttype == "WITHDRAWAL":
        return [(cgl, "D", aid), ("1000", "C", None)]
    if ttype == "FEE":
        return [(cgl, "D", aid), ("4200", "C", None)]
    if ttype == "INTEREST":
        return [("5100", "D", None), (cgl, "C", aid)]
    if ttype == "CARD_PURCHASE":
        return [(cgl, "D", aid), ("1000", "C", None)]
    if ttype == "TRANSFER_OUT":
        if counterparty_aid is not None:
            return [(cgl, "D", aid), (customer_gl_code(counterparty_aid), "C", counterparty_aid)]
        return [(cgl, "D", aid), ("1000", "C", None)]
    if ttype == "TRANSFER_IN":
        return [("1000", "D", None), (cgl, "C", aid)]
    if ttype == "LOAN_DISBURSEMENT":
        return [("1210", "D", None), (cgl, "C", aid)]
    if ttype == "LOAN_REPAYMENT":
        return [(cgl, "D", aid), ("1210", "C", None)]
    raise ValueError(ttype)

txn_rows = []
journal_rows = []
notif_rows = []
txn_ids_by_account = {}  # persists across list resets, for later cross-references (e.g. complaints)

def post_transaction(account_id, ttype, channel, amount, value_dt, counterparty_account_id=None,
                      beneficiary_id=None, card_id=None, atm_id=None, branch_id=None, device_id=None):
    tid = nid("transactions")
    ccy = account_currency[account_id]
    txn_rows.append((tid, f"TXN-{tid:09d}", account_id, counterparty_account_id, beneficiary_id, card_id,
                      atm_id, branch_id, device_id, ttype, channel, round(amount, 2), ccy,
                      value_dt.date(), value_dt, "POSTED", None))
    txn_ids_by_account.setdefault(account_id, []).append(tid)
    for gl_code, dc, jaid in journal_for(ttype, account_id, counterparty_account_id):
        journal_rows.append((nid("journal"), tid, gl_id_of[gl_code], jaid, dc, round(amount, 2), value_dt))
    if amount > 25000:
        notif_rows.append((nid("notifications"), customer_of_account[account_id], random.choice(["MOBILE", "ONLINE"]),
                            "TXN_ALERT", f"txn_alert_template#{ttype.lower()}", tid, value_dt, "SENT"))
    return tid

customer_of_account = {aid: cid for cid, accs in accounts_by_customer.items() for aid in accs}

ACTIVITY_RATE = {"SAV_STD": 1.3, "SAV_PREMIUM": 1.8, "SAV_SALARY": 2.5, "CUR_STD": 4.5, "CUR_BUSINESS": 7.0}
all_open_accounts = [aid for aid in account_currency if not account_product[aid].startswith("TD_")]

for aid in all_open_accounts:
    cid = customer_of_account[aid]
    product = account_product[aid]
    rate = ACTIVITY_RATE.get(product, 1.0)
    win_start = max(account_opened[aid].date(), HIST_START)
    win_end = TODAY
    if account_status[aid] == "CLOSED":
        win_end = min(win_end, account_opened[aid].date() + dt.timedelta(days=random.randint(200, 700)))
    if win_end <= win_start:
        continue
    months = max(1, (win_end - win_start).days // 30)
    n_txns = max(0, int(random.gauss(rate * months, max(1.0, rate * months * 0.3))))

    has_card = aid in cards_by_account
    my_devices = devices_by_customer.get(cid, [])

    for _ in range(n_txns):
        vdt = rand_dt(win_start, win_end)
        weights = {"DEPOSIT": 22, "WITHDRAWAL": 18, "TRANSFER_OUT": 16, "TRANSFER_IN": 10, "FEE": 4,
                   "CARD_PURCHASE": 30 if has_card else 0}
        ttype = random.choices(list(weights.keys()), weights=list(weights.values()))[0]

        if ttype == "CARD_PURCHASE":
            amount = abs(random.lognormvariate(6.2, 0.9))
            card_id = random.choice(cards_by_account[aid])
            post_transaction(aid, ttype, random.choices(["POS", "ONLINE"], weights=[70, 30])[0], amount, vdt,
                              card_id=card_id, device_id=random.choice(my_devices) if random.random() < 0.3 else None)
        elif ttype == "DEPOSIT":
            amount = abs(random.lognormvariate(9.9, 1.0))
            channel = random.choices(["BRANCH", "ATM", "MOBILE"], weights=[35, 30, 35])[0]
            aid_atm = random.choice(atm_ids_by_branch.get(random.choice(branch_ids), [None])) if channel == "ATM" else None
            post_transaction(aid, ttype, channel, amount, vdt,
                              branch_id=random.choice(branch_ids) if channel == "BRANCH" else None,
                              atm_id=aid_atm)
        elif ttype == "WITHDRAWAL":
            amount = abs(random.lognormvariate(8.7, 1.0))
            channel = random.choices(["ATM", "BRANCH"], weights=[75, 25])[0]
            aid_atm = random.choice(atm_ids_by_branch.get(random.choice(branch_ids), [None])) if channel == "ATM" else None
            post_transaction(aid, ttype, channel, amount, vdt,
                              branch_id=random.choice(branch_ids) if channel == "BRANCH" else None,
                              atm_id=aid_atm)
        elif ttype == "FEE":
            post_transaction(aid, ttype, "ONLINE", random.choice([50, 100, 150, 200, 500]), vdt)
        elif ttype == "TRANSFER_OUT":
            amount = abs(random.lognormvariate(9.0, 1.1))
            channel = random.choices(["MOBILE", "ONLINE", "BRANCH"], weights=[50, 35, 15])[0]
            dev = random.choice(my_devices) if my_devices and channel in ("MOBILE", "ONLINE") else None
            if random.random() < 0.55 and len(all_open_accounts) > 1:
                dest = random.choice(all_open_accounts)
                if dest != aid:
                    post_transaction(aid, ttype, channel, amount, vdt, counterparty_account_id=dest, device_id=dev)
            else:
                post_transaction(aid, ttype, channel, amount, vdt, device_id=dev)
        elif ttype == "TRANSFER_IN":
            amount = abs(random.lognormvariate(9.0, 1.1))
            post_transaction(aid, ttype, random.choices(["MOBILE", "ONLINE", "BRANCH"], weights=[45, 35, 20])[0], amount, vdt)

    # monthly interest for interest-bearing savings products
    if product in ("SAV_STD", "SAV_PREMIUM", "SAV_SALARY"):
        rate_annual = dict((c, r) for c, n, cat, cc, rt, r, *_ in PRODUCTS)[product] or 0
        d = win_start.replace(day=1)
        while d <= win_end:
            if d >= win_start:
                interest_amt = random.uniform(100, 800) * (rate_annual / 2.0 if rate_annual else 1)
                if interest_amt > 0.5:
                    post_transaction(aid, "INTEREST", "ONLINE", interest_amt, dt.datetime.combine(d, dt.time(2, 0)))
            d = (d.replace(day=1) + dt.timedelta(days=32)).replace(day=1)

bulk_insert("payments.transactions",
            ["transaction_id", "txn_reference", "account_id", "counterparty_account_id", "beneficiary_id",
             "card_id", "atm_id", "branch_id", "device_id", "transaction_type_code", "channel_code",
             "amount", "currency_code", "value_date", "posted_at", "txn_status", "reversal_of_transaction_id"],
            txn_rows)
bulk_insert("general_ledger.journal_entries",
            ["entry_id", "transaction_id", "gl_account_id", "account_id", "debit_credit", "amount", "posted_at"],
            journal_rows)
conn.commit()
print(f"[{dt.datetime.now()-t0}] {len(txn_rows)} transactions + {len(journal_rows)} journal entries posted (balances updated via trigger)")
TXN_COLS = ["transaction_id", "txn_reference", "account_id", "counterparty_account_id", "beneficiary_id",
            "card_id", "atm_id", "branch_id", "device_id", "transaction_type_code", "channel_code",
            "amount", "currency_code", "value_date", "posted_at", "txn_status", "reversal_of_transaction_id"]
JE_COLS = ["entry_id", "transaction_id", "gl_account_id", "account_id", "debit_credit", "amount", "posted_at"]
txn_rows = []
journal_rows = []

# ---------------------------------------------------------------------------
# deposits.term_deposits / deposits.deposit_interest_postings
# ---------------------------------------------------------------------------
TD_TENOR = {"TD_3M": 3, "TD_6M": 6, "TD_12M": 12, "TD_24M": 24}
td_rows, dip_rows = [], []
for aid, product in account_product.items():
    if not product.startswith("TD_"):
        continue
    tenure = TD_TENOR[product]
    rate = dict((c, r) for c, n, cat, cc, rt, r, *_ in PRODUCTS)[product]
    principal = round(random.uniform(25000, 1000000), 2)
    start = account_opened[aid].date()
    maturity = (start.replace(day=1) + dt.timedelta(days=32 * tenure)).replace(day=min(start.day, 28))
    status = "MATURED" if maturity < TODAY else ("CLOSED_EARLY" if random.random() < 0.03 else "ACTIVE")
    tdid = nid("term_deposits")
    td_rows.append((tdid, aid, principal, rate, tenure, start, maturity,
                     random.choice(["AUTO_RENEW", "PAYOUT", "TRANSFER"]), status))

    fund_tid = post_transaction(aid, "DEPOSIT", "BRANCH", principal, dt.datetime.combine(start, dt.time(10, 0)),
                                 branch_id=random.choice(branch_ids))
    d = (start.replace(day=1) + dt.timedelta(days=32)).replace(day=1)
    end_post = min(maturity, TODAY)
    while d <= end_post:
        interest_amt = round(principal * (rate / 100.0) / 12.0, 2)
        idt = dt.datetime.combine(d, dt.time(3, 0))
        itid = post_transaction(aid, "INTEREST", "ONLINE", interest_amt, idt)
        dip_rows.append((nid("dip"), tdid, aid, d, interest_amt, itid))
        d = (d.replace(day=1) + dt.timedelta(days=32)).replace(day=1)

bulk_insert("payments.transactions", TXN_COLS, txn_rows)
bulk_insert("general_ledger.journal_entries", JE_COLS, journal_rows)
print(f"[{dt.datetime.now()-t0}] {len(txn_rows)} funding/interest transactions posted for term deposits")
txn_rows = []
journal_rows = []

bulk_insert("deposits.term_deposits",
            ["term_deposit_id", "account_id", "principal_amount", "interest_rate", "tenure_months", "start_date",
             "maturity_date", "maturity_instruction", "status"], td_rows)
bulk_insert("deposits.deposit_interest_postings",
            ["posting_id", "term_deposit_id", "account_id", "posting_date", "interest_amount", "transaction_id"],
            dip_rows)
conn.commit()
print(f"[{dt.datetime.now()-t0}] {len(td_rows)} term deposits, {len(dip_rows)} interest postings loaded")

# ---------------------------------------------------------------------------
# lending — applications, loans, guarantors, collateral, schedule, payments,
# collections, recovery, write-off
#
# The approval/refer/decline decision is fully deterministic (credit/rules.py
# + credit/affordability.py — the same rule shapes and thresholds the live
# credit_management service uses), driven by real income/employment/KYC/
# sanctions data and by each customer's own prior lending history computed
# strictly as-of that application's date. Only the eventual repayment
# behavior (whether an approved loan actually goes delinquent) stays
# probabilistic — see default_probability() — so the ML model trained on
# this data has real risk signal to learn, not the generator's own rule.
# ---------------------------------------------------------------------------
from credit.affordability import (  # noqa: E402
    calculate_credit_metrics, estimate_collateral_value, estimate_other_monthly_obligations,
    synthetic_credit_score,
)
from credit.rules import PRODUCT_POLICIES, decide_application, evaluate_hard_rules  # noqa: E402

loan_eligible_customers = [r for r in cust_rows if r[9] in ("ACTIVE", "DORMANT")
                            and (r[2] == "INDIVIDUAL" or r[2] == "ENTITY")]
individual_customers = [r for r in loan_eligible_customers if r[2] == "INDIVIDUAL"]

# Per-customer inputs built from the rows the customer-generation loop
# already produced — never randomly assigned independently of the
# customer (empl_rows[1]/[4]/[6]/[7] = customer_id/type/start/end;
# income_rows[1]/[3]/[5]/[7] = customer_id/amount/frequency/verification;
# individual income is always MONTHLY, entity income is always ANNUAL).
employment_type_by_customer = {row[1]: row[4] for row in empl_rows}
employment_start_by_customer = {row[1]: row[6] for row in empl_rows}
employment_end_by_customer = {row[1]: row[7] for row in empl_rows}
income_verified_by_customer = {row[1]: row[7] == "VERIFIED" for row in income_rows}
_income_freq_by_customer = {row[1]: row[5] for row in income_rows}


def monthly_income_of(cid: int) -> float:
    amt = monthly_income_by_customer.get(cid)
    if amt is None:
        return 0.0
    return amt / 12.0 if _income_freq_by_customer.get(cid) == "ANNUAL" else amt


monthly_income_by_customer = {row[1]: row[3] for row in income_rows}

app_rows, loan_rows, guarantor_rows, collateral_rows = [], [], [], []
schedule_rows, loanpay_rows, collections_rows, recovery_rows, writeoff_rows = [], [], [], [], []
review_rows = []

secured_products = {"HOME_LOAN": "REAL_ESTATE", "AUTO_LOAN": "VEHICLE"}
loan_id_of_app = {}
LOAN_AMOUNT_RANGE = {
    "PERSONAL_LOAN": (50000, 1000000), "HOME_LOAN": (1000000, 8000000), "AUTO_LOAN": (200000, 1500000),
    "EDUCATION_LOAN": (100000, 2000000), "SME_LOAN": (200000, 5000000),
}


@dataclass
class _LoanHistoryEntry:
    """One customer's disbursed-loan history, tracked as generation
    proceeds in application-date order — this is what makes
    existing_monthly_obligations/previous_loan_count/previous_default_count
    real (derived from this customer's own prior loans) instead of random,
    and what keeps every history feature leakage-safe: a later application
    can only ever see an earlier loan's *already-realized* state as of its
    own application_date, never that loan's eventual final outcome if it
    hasn't happened yet.
    """
    emi_amount: float
    principal_amount: float
    disbursed_at: dt.date
    maturity_date: dt.date
    write_off_date: dt.date | None
    default_event_date: dt.date | None  # date the loan first goes delinquent, if it ever does
    final_max_dpd: int
    final_on_time_rate: float


loans_by_customer: dict[int, list[_LoanHistoryEntry]] = {}


def _credit_history_as_of(cid: int, as_of: dt.date) -> dict:
    entries = loans_by_customer.get(cid, [])
    started = [e for e in entries if e.disbursed_at <= as_of]
    active = [e for e in started if as_of < (e.write_off_date or e.maturity_date)]
    realized_defaults = [e for e in started if e.default_event_date is not None and e.default_event_date <= as_of]
    _realized_ids = {id(e) for e in realized_defaults}
    on_time_rates = [
        (e.final_on_time_rate if id(e) in _realized_ids else 1.0)  # not-yet-realized risk stays "good so far"
        for e in started
    ]
    return {
        "existing_bank_emi": round(sum(e.emi_amount for e in active), 2),
        # Upper-bound approximation: sums each active loan's original
        # principal rather than its true remaining balance (no per-day
        # amortization ledger is tracked here) — documented simplification,
        # not a random/independent figure.
        "existing_outstanding": round(sum(e.principal_amount for e in active), 2),
        "previous_loan_count": len(started),
        "previous_default_count": len(realized_defaults),
        "max_previous_dpd": max((e.final_max_dpd for e in realized_defaults), default=0),
        "dpd_30_count": sum(1 for e in realized_defaults if e.final_max_dpd >= 30),
        "dpd_60_count": sum(1 for e in realized_defaults if e.final_max_dpd >= 60),
        "dpd_90_count": sum(1 for e in realized_defaults if e.final_max_dpd >= 90),
        "repayment_rate": (sum(on_time_rates) / len(on_time_rates)) if on_time_rates else 1.0,
        "credit_history_months": (
            round((as_of - min(e.disbursed_at for e in started)).days / 30.44) if started else 0
        ),
    }


# Generate application *intents* first — same draw as before — then sort
# by application_date before deciding anything. This ordering is what lets
# "previous_loan_count"/"previous_default_count"/existing obligations be
# computed from a customer's *actual* prior applications instead of their
# final lifetime totals, which would leak a later loan's existence into an
# earlier decision.
N_APPLICATIONS = 700
_application_intents = []
for _ in range(N_APPLICATIONS):
    cust = random.choice(loan_eligible_customers)
    cid = cust[0]
    if cid not in accounts_by_customer or not accounts_by_customer[cid]:
        continue
    product_code = "SME_LOAN" if cust[2] == "ENTITY" else random.choice(LOAN_PRODUCTS)
    app_date = rand_dt(dt.date(2022, 1, 1), TODAY - dt.timedelta(days=30))
    lo_amt, hi_amt = LOAN_AMOUNT_RANGE[product_code]
    requested = round(random.uniform(lo_amt, hi_amt), 2)
    tenure_req = random.choice([12, 24, 36, 48, 60] if product_code != "HOME_LOAN" else [60, 120, 180, 240])
    _application_intents.append((app_date, cust, product_code, requested, tenure_req))
_application_intents.sort(key=lambda t: t[0])

for app_date, cust, product_code, requested, tenure_req in _application_intents:
    cid = cust[0]
    customer_type = cust[2]
    policy = PRODUCT_POLICIES[product_code]
    app_date_d = app_date.date()

    age_years = (app_date_d - cust[4]).days / 365.25 if cust[4] else 0.0
    monthly_income = monthly_income_of(cid)
    income_verified = income_verified_by_customer.get(cid, False)

    if customer_type == "ENTITY":
        emp_start = incorporation_date_by_customer.get(cid)
        employment_years = (app_date_d - emp_start).days / 365.25 if emp_start else 0.0
    else:
        emp_start = employment_start_by_customer.get(cid)
        emp_end = employment_end_by_customer.get(cid)
        if emp_start is None:
            employment_years = 0.0
        elif emp_end is not None and app_date_d > emp_end:
            employment_years = 0.0  # no longer at that job as of this application
        else:
            employment_years = max(0.0, (app_date_d - emp_start).days / 365.25)

    history = _credit_history_as_of(cid, app_date_d)
    credit_score = synthetic_credit_score(
        previous_default_count=history["previous_default_count"], max_previous_dpd=history["max_previous_dpd"],
        repayment_rate=history["repayment_rate"] if history["previous_loan_count"] else None,
        employment_type=employment_type_by_customer.get(cid), age_years=age_years,
    )
    other_obligations = estimate_other_monthly_obligations(monthly_income)

    collateral_value = None
    vehicle_age_years = None
    collateral_provided = True
    if product_code in secured_products:
        # A small share of secured-product applicants don't have a
        # collateral valuation on file yet — a real, distinct failure mode
        # from LTV being too high (no asset to value at all vs. an asset
        # that's worth too little relative to the loan).
        collateral_provided = random.random() >= 0.04
        if collateral_provided:
            collateral_value = estimate_collateral_value(requested)
        if product_code == "AUTO_LOAN":
            vehicle_age_years = round(random.uniform(0, 12), 1)

    rate = dict((c, r) for c, n, cat, cc, rt, r, *_ in PRODUCTS)[product_code]
    metrics = calculate_credit_metrics(
        monthly_income=monthly_income, existing_bank_emi=history["existing_bank_emi"],
        other_monthly_obligations=other_obligations, requested_amount=requested,
        annual_rate_pct=rate, tenure_months=tenure_req, credit_score=credit_score,
        collateral_value=collateral_value,
    )

    forced_decision, rule_results = evaluate_hard_rules(
        policy, customer_type=customer_type, age_years=age_years,
        kyc_status=kyc_status_by_customer.get(cid, "PENDING"),
        sanctions_disposition=sanctions_disposition_by_customer.get(cid), monthly_income=monthly_income,
        income_verified=income_verified, employment_years=employment_years, credit_score=credit_score,
        requested_amount=requested, has_required_documents=has_proof_of_address_by_customer.get(cid, False),
        collateral_provided=collateral_provided, ltv=metrics.ltv, vehicle_age_years=vehicle_age_years,
    )
    decision = decide_application(policy, metrics.foir, forced_decision)
    first_failed = next((r for r in rule_results if not r.passed), None)

    appid = nid("loan_applications")
    decision_date = app_date + dt.timedelta(days=random.randint(2, 21))
    decider = random.choice(credit_employee_ids) if credit_employee_ids else random.choice(employee_ids)

    # Everything the ML feature-extraction pipeline needs is captured here,
    # as-of this exact application_date/decision_date — extract_features.py
    # reads these straight out of application_payload rather than
    # re-deriving "as of application date" history in SQL a second time,
    # which is what actually keeps the leakage-safety guarantee a single
    # source of truth instead of two implementations that could drift.
    payload = {
        "credit_score": credit_score, "other_monthly_obligations": other_obligations,
        "foir": metrics.foir, "dti": metrics.dti, "lti": metrics.lti,
        "income_stability": income_stability_for(employment_type_by_customer.get(cid)),
        "existing_loan_count": history["previous_loan_count"],
        "existing_bank_emi": history["existing_bank_emi"],
        "existing_monthly_obligations": metrics.existing_monthly_obligations,
        "existing_outstanding": history["existing_outstanding"],
        "previous_default_count": history["previous_default_count"],
        "max_previous_dpd": history["max_previous_dpd"],
        "dpd_30_count": history["dpd_30_count"],
        "dpd_60_count": history["dpd_60_count"],
        "dpd_90_count": history["dpd_90_count"],
        "repayment_rate": round(history["repayment_rate"], 4),
        "late_payment_rate": round(1.0 - history["repayment_rate"], 4),
        "credit_history_months": history["credit_history_months"],
        "age_at_application": round(age_years, 2),
        "employment_months": round(employment_years * 12, 1),
        "income_verified": income_verified,
        "monthly_income": monthly_income,
    }
    if collateral_value is not None:
        payload["collateral_value"] = collateral_value
        payload["ltv"] = metrics.ltv
    if vehicle_age_years is not None:
        payload["vehicle_age_years"] = vehicle_age_years

    final_decision = decision
    if decision == "REFER":
        # A manual reviewer clears the queue a few days later — genuinely
        # marginal cases split roughly evenly rather than defaulting to
        # either outcome.
        resolved_at = decision_date + dt.timedelta(days=random.randint(1, 10))
        review_approved = random.random() < 0.55
        review_rows.append((
            nid("reviews"), appid,
            random.choice(credit_employee_ids) if credit_employee_ids else random.choice(employee_ids),
            first_failed.detail if first_failed else f"FOIR {metrics.foir:.1%} in manual-review band",
            "APPROVED" if review_approved else "DECLINED",
            "Cleared on manual underwriting review" if review_approved else "Declined on manual underwriting review",
            random.choice(credit_employee_ids) if credit_employee_ids else random.choice(employee_ids),
            resolved_at, decision_date,
        ))
        final_decision = "APPROVE" if review_approved else "DECLINE"

    if final_decision == "DECLINE":
        rejection_reason = first_failed.detail if first_failed else f"FOIR {metrics.foir:.1%} exceeds decline threshold"
        if decision == "REFER":
            rejection_reason = "Declined on manual underwriting review"
        status = random.choices(["REJECTED", "WITHDRAWN"], weights=[90, 10])[0]
        app_rows.append((appid, f"APP-{appid:07d}", cid, product_id_of[product_code], requested, tenure_req,
                          app_date, status, decision_date, decider,
                          rejection_reason if status == "REJECTED" else None,
                          psycopg2.extras.Json(payload)))
        continue

    # APPROVE (directly, or via a resolved REFER) — proceeds to disbursement.
    app_rows.append((appid, f"APP-{appid:07d}", cid, product_id_of[product_code], requested, tenure_req,
                      app_date, "APPROVED", decision_date, decider, None, psycopg2.extras.Json(payload)))

    principal = round(requested * random.uniform(0.85, 1.0), 2)
    disb_account = random.choice(accounts_by_customer[cid])
    disb_date = decision_date + dt.timedelta(days=random.randint(1, 5))
    monthly_rate = rate / 100.0 / 12.0
    emi = round(principal * monthly_rate / (1 - (1 + monthly_rate) ** (-tenure_req)), 2) if monthly_rate > 0 else round(principal / tenure_req, 2)
    maturity = disb_date.date() + dt.timedelta(days=30 * tenure_req)

    loanid = nid("loans")
    loan_id_of_app[appid] = loanid
    disb_tid = post_transaction(disb_account, "LOAN_DISBURSEMENT", "BRANCH", principal,
                                 dt.datetime.combine(disb_date.date(), dt.time(11, 0)),
                                 branch_id=random.choice(branch_ids))

    # Probabilistic repayment outcome — depends on the same real risk
    # factors the decision used (FOIR/DTI/history/LTV), not on the
    # decision itself, so the eventual label isn't just a restatement of
    # the generator's own approval rule (see default_probability's own
    # docstring for why that distinction matters for the ML model).
    default_prob = default_probability(
        employment_type_by_customer.get(cid), monthly_income, requested, tenure_req, age_years,
        foir=metrics.foir, dti=metrics.dti, previous_default_count=history["previous_default_count"],
        max_previous_dpd=history["max_previous_dpd"], credit_history_months=history["credit_history_months"],
        ltv=metrics.ltv,
    )
    risk_tier = "LOW" if default_prob < DEFAULT_BASE_RATE * 0.7 else ("HIGH" if default_prob > DEFAULT_BASE_RATE * 1.3 else "MEDIUM")
    is_delinquent = random.random() < default_prob
    default_after = random.randint(3, tenure_req) if is_delinquent else None

    outstanding = principal
    overdue_days = 0
    max_dpd_reached = 0
    on_time_count = 0
    counted_installments = 0
    balance = principal
    for i in range(1, tenure_req + 1):
        due = disb_date.date() + dt.timedelta(days=30 * i)
        if due > TODAY:
            schedule_rows.append((nid("schedule"), loanid, i, due, None, None, None, "PENDING"))
            continue
        interest_due = round(balance * monthly_rate, 2)
        principal_due = round(emi - interest_due, 2)
        balance = max(0, balance - principal_due)
        sched_id = nid("schedule")
        counted_installments += 1

        if default_after is not None and i >= default_after:
            # High-risk tier past its default point: DPD escalates rather
            # than jumping straight from PAID to a single terminal OVERDUE.
            months_since_default = i - default_after
            dpd = min(30 + months_since_default * 30, 180)
            max_dpd_reached = max(max_dpd_reached, dpd)
            overdue_days = max(overdue_days, dpd)
            schedule_rows.append((sched_id, loanid, i, due, principal_due, interest_due,
                                   round(principal_due + interest_due, 2), "OVERDUE"))
        elif risk_tier == "MEDIUM" and random.random() < 0.30:
            # Medium risk: scattered late payments that still eventually
            # pay — drags repayment_rate down without ever registering a
            # real 30+ DPD bucket.
            late_days = random.randint(5, 20)
            pay_dt = dt.datetime.combine(due + dt.timedelta(days=late_days), dt.time(9, 0))
            schedule_rows.append((sched_id, loanid, i, due, principal_due, interest_due,
                                   round(principal_due + interest_due, 2), "PAID"))
            if pay_dt.date() <= TODAY:
                ptid = post_transaction(disb_account, "LOAN_REPAYMENT", random.choice(["MOBILE", "BRANCH", "ONLINE"]),
                                         round(principal_due + interest_due, 2), pay_dt)
                loanpay_rows.append((nid("loan_payments"), loanid, sched_id, ptid, pay_dt,
                                      round(principal_due + interest_due, 2), random.choice(["AUTO_DEBIT", "TRANSFER", "BRANCH"])))
                outstanding = balance
        else:
            on_time_count += 1
            pay_dt = dt.datetime.combine(due + dt.timedelta(days=random.randint(-2, 5)), dt.time(9, 0))
            schedule_rows.append((sched_id, loanid, i, due, principal_due, interest_due,
                                   round(principal_due + interest_due, 2), "PAID"))
            if pay_dt.date() <= TODAY:
                ptid = post_transaction(disb_account, "LOAN_REPAYMENT", random.choice(["MOBILE", "BRANCH", "ONLINE"]),
                                         round(principal_due + interest_due, 2), pay_dt)
                loanpay_rows.append((nid("loan_payments"), loanid, sched_id, ptid, pay_dt,
                                      round(principal_due + interest_due, 2), random.choice(["AUTO_DEBIT", "TRANSFER", "BRANCH"])))
                outstanding = balance

    loan_status = "ACTIVE"
    write_off_flag = False
    if is_delinquent and overdue_days > 0:
        loan_status = "DEFAULTED" if overdue_days < 150 else "WRITTEN_OFF"
        write_off_flag = loan_status == "WRITTEN_OFF"
    elif outstanding <= 0.5:
        loan_status = "CLOSED"

    loan_rows.append((loanid, f"LN-{loanid:07d}", appid, cid, disb_account, product_id_of[product_code],
                       principal, rate, tenure_req, emi, round(max(0, outstanding), 2),
                       disb_date, maturity, loan_status, overdue_days))

    default_event_date = None
    if default_after is not None and default_after <= tenure_req:
        default_event_date = disb_date.date() + dt.timedelta(days=30 * default_after)
    write_off_date = (TODAY - dt.timedelta(days=random.randint(1, 30))) if write_off_flag else None
    loans_by_customer.setdefault(cid, []).append(_LoanHistoryEntry(
        emi_amount=emi, principal_amount=principal, disbursed_at=disb_date.date(), maturity_date=maturity,
        write_off_date=write_off_date,
        default_event_date=default_event_date, final_max_dpd=max_dpd_reached,
        final_on_time_rate=(on_time_count / counted_installments) if counted_installments else 1.0,
    ))

    if random.random() < 0.22:
        guarantor = random.choice(individual_customers)
        if guarantor[0] != cid:
            guarantor_rows.append((nid("guarantors"), loanid, guarantor[0], round(principal * 0.5, 2),
                                    disb_date.date() - dt.timedelta(days=random.randint(1, 10))))

    if product_code in secured_products:
        collateral_rows.append((nid("collateral"), loanid, secured_products[product_code],
                                 f"{secured_products[product_code].title()} pledged against {product_code}",
                                 collateral_value, disb_date.date() - dt.timedelta(days=random.randint(5, 30)),
                                 f"VAL-{random.randint(10000,99999)}"))

    if overdue_days > 0:
        bucket = "1-30_DAYS" if overdue_days <= 30 else "31-60_DAYS" if overdue_days <= 60 else "61-90_DAYS" if overdue_days <= 90 else "90+_DAYS"
        collections_rows.append((nid("collections"), loanid, dt.datetime.combine(TODAY - dt.timedelta(days=overdue_days), dt.time(9, 0)),
                                  random.choice(employee_ids), bucket, "OPEN" if loan_status != "WRITTEN_OFF" else "CLOSED", None))
        if random.random() < 0.3:
            recovered = round(outstanding * random.uniform(0.1, 0.6), 2)
            recovery_rows.append((nid("recovery"), loanid, TODAY - dt.timedelta(days=random.randint(1, overdue_days)),
                                   recovered, random.choice(["LEGAL", "SETTLEMENT", "COLLATERAL_SALE"])))
        if write_off_flag:
            writeoff_rows.append((nid("writeoff"), loanid, write_off_date,
                                   round(outstanding, 2), random.choice(credit_employee_ids) if credit_employee_ids else random.choice(employee_ids),
                                   "Exhausted collections and recovery efforts"))

bulk_insert("payments.transactions", TXN_COLS, txn_rows)
bulk_insert("general_ledger.journal_entries", JE_COLS, journal_rows)
print(f"[{dt.datetime.now()-t0}] {len(txn_rows)} disbursement/repayment transactions posted for loans")
txn_rows = []
journal_rows = []

bulk_insert("lending.loan_applications",
            ["application_id", "application_number", "customer_id", "product_id", "requested_amount",
             "requested_tenure_months", "application_date", "status", "decision_date", "decision_by",
             "rejection_reason", "application_payload"],
            app_rows)
bulk_insert("lending.loans",
            ["loan_id", "loan_account_number", "application_id", "customer_id", "disbursement_account_id",
             "product_id", "principal_amount", "interest_rate", "tenure_months", "emi_amount",
             "outstanding_principal", "disbursed_at", "maturity_date", "loan_status", "overdue_days"], loan_rows)
bulk_insert("lending.application_reviews",
            ["review_id", "application_id", "assigned_to", "reason", "status", "reviewer_comments",
             "resolved_by", "resolved_at", "created_at"], review_rows)
bulk_insert("lending.loan_guarantors",
            ["guarantor_id", "loan_id", "guarantor_customer_id", "guarantee_amount", "consent_date"], guarantor_rows)
bulk_insert("lending.collateral",
            ["collateral_id", "loan_id", "collateral_type", "description", "declared_value", "valuation_date",
             "valuer_reference"], collateral_rows)
bulk_insert("lending.repayment_schedule",
            ["schedule_id", "loan_id", "installment_no", "due_date", "principal_due", "interest_due",
             "total_due", "status"], schedule_rows)
bulk_insert("lending.loan_payments",
            ["payment_id", "loan_id", "schedule_id", "transaction_id", "payment_date", "amount_paid", "payment_mode"],
            loanpay_rows)
bulk_insert("lending.collections",
            ["collection_case_id", "loan_id", "opened_at", "assigned_to", "delinquency_bucket", "status", "closed_at"],
            collections_rows)
bulk_insert("lending.recovery",
            ["recovery_id", "loan_id", "recovery_date", "amount_recovered", "recovery_method"], recovery_rows)
bulk_insert("lending.write_off",
            ["write_off_id", "loan_id", "write_off_date", "write_off_amount", "approved_by", "reason"], writeoff_rows)

conn.commit()
n_approved = sum(1 for a in app_rows if a[7] == "APPROVED")
n_declined = sum(1 for a in app_rows if a[7] == "REJECTED")
n_withdrawn = sum(1 for a in app_rows if a[7] == "WITHDRAWN")
print(f"[{dt.datetime.now()-t0}] lending: {len(app_rows)} applications "
      f"({n_approved} approved, {len(review_rows)} referred for review, {n_declined} declined, {n_withdrawn} withdrawn), "
      f"{len(loan_rows)} loans, {len(schedule_rows)} schedule rows, {len(loanpay_rows)} payments, "
      f"{len(collections_rows)} collections cases")

# ---------------------------------------------------------------------------
# security.security_actions — watchlist screening itself now generated
# earlier (see the block right after customer generation), since the
# credit generator needs it before any loan decision.
# ---------------------------------------------------------------------------
secaction_rows = []
for cid in customer_id_of_code.values():
    for _ in range(random.choices([0, 1, 2, 3], weights=[35, 35, 20, 10])[0]):
        atype = random.choices(["PIN_RESET", "PASSWORD_RESET", "CARD_BLOCK", "ACCOUNT_FREEZE"],
                                 weights=[35, 40, 20, 5])[0]
        accs = accounts_by_customer.get(cid, [])
        acc = random.choice(accs) if accs and atype == "ACCOUNT_FREEZE" else None
        card = None
        if atype == "CARD_BLOCK" and accs:
            cand = [c for a in accs for c in cards_by_account.get(a, [])]
            card = random.choice(cand) if cand else None
        self_service = random.random() < 0.7
        secaction_rows.append((nid("secactions"), cid, acc, card, atype,
                                random.choice(["Customer requested", "Suspicious activity reported",
                                                "Lost/stolen card", "Forgotten credentials"]),
                                None if self_service else random.choice(employee_ids),
                                rand_dt(dt.date(2023, 1, 1), TODAY)))
bulk_insert("security.security_actions",
            ["action_id", "customer_id", "account_id", "card_id", "action_type", "reason", "performed_by",
             "performed_at"], secaction_rows)

conn.commit()
print(f"[{dt.datetime.now()-t0}] {len(screening_rows)} watchlist screenings, {len(secaction_rows)} security actions loaded")

# ---------------------------------------------------------------------------
# security.login_sessions
# ---------------------------------------------------------------------------
login_rows = []
for cid in customer_id_of_code.values():
    devs = devices_by_customer.get(cid, [])
    if not devs:
        continue
    for _ in range(random.randint(5, 90)):
        login_at = rand_dt(dt.date(2024, 1, 1), TODAY)
        login_rows.append((nid("sessions"), cid, random.choice(devs), login_at,
                            login_at + dt.timedelta(minutes=random.randint(1, 40)),
                            f"{random.randint(1,223)}.{random.randint(0,255)}.{random.randint(0,255)}.{random.randint(1,254)}",
                            random.choices(["MOBILE", "ONLINE"], weights=[75, 25])[0],
                            random.choices(["SUCCESS", "FAILED", "LOCKED"], weights=[94, 5, 1])[0]))
bulk_insert("security.login_sessions",
            ["session_id", "customer_id", "device_id", "login_at", "logout_at", "ip_address", "channel_code",
             "login_status"], login_rows)
conn.commit()
print(f"[{dt.datetime.now()-t0}] {len(login_rows)} login sessions loaded")

# ---------------------------------------------------------------------------
# core.complaints
# ---------------------------------------------------------------------------
complaint_rows = []
all_customer_ids = list(customer_id_of_code.values())
for _ in range(150):
    cid = random.choice(all_customer_ids)
    accs = accounts_by_customer.get(cid, [])
    if not accs:
        continue
    category = random.choices(["SERVICE", "CHARGES", "FRAUD_DISPUTE", "OTHER"], weights=[40, 30, 15, 15])[0]
    acc = random.choice(accs)
    related_txn = None
    if category == "FRAUD_DISPUTE":
        cand = txn_ids_by_account.get(acc, [])
        related_txn = random.choice(cand) if cand else None
    raised = rand_dt(dt.date(2024, 1, 1), TODAY)
    status = random.choices(["OPEN", "IN_PROGRESS", "RESOLVED", "CLOSED"], weights=[15, 15, 30, 40])[0]
    complaint_rows.append((nid("complaints"), cid, acc, related_txn, category,
                            {"SERVICE": "Branch service quality complaint", "CHARGES": "Disputed fee charge",
                             "FRAUD_DISPUTE": "Customer disputes an unrecognized transaction",
                             "OTHER": "General inquiry escalated as complaint"}[category],
                            status, raised, raised + dt.timedelta(days=random.randint(1, 20)) if status in ("RESOLVED", "CLOSED") else None,
                            random.choice(employee_ids)))
bulk_insert("core.complaints",
            ["complaint_id", "customer_id", "account_id", "related_transaction_id", "category", "description",
             "status", "raised_at", "resolved_at", "handled_by"], complaint_rows)
conn.commit()
print(f"[{dt.datetime.now()-t0}] {len(complaint_rows)} complaints loaded")

# ---------------------------------------------------------------------------
# notification.notifications — reminders on top of the transaction alerts
# already generated in post_transaction()
# ---------------------------------------------------------------------------
reminder_rows = []
for kyc in kyc_rows:
    _, cid, level, kstatus, is_pep, *_ , next_due, reviewer = kyc
    if (next_due - dt.timedelta(days=90)) <= TODAY <= next_due:
        reminder_rows.append((nid("notifications"), cid, "MOBILE", "KYC_REMINDER", "kyc_review_reminder", None,
                               rand_dt(TODAY - dt.timedelta(days=30), TODAY), "SENT"))
for sched in schedule_rows:
    _, loanid, inst_no, due, pdue, idue, total, sstatus = sched
    if sstatus == "PENDING" and due <= TODAY + dt.timedelta(days=7):
        loan = next((l for l in loan_rows if l[0] == loanid), None)
        if loan:
            reminder_rows.append((nid("notifications"), loan[3], "MOBILE", "PAYMENT_DUE", "loan_payment_due_reminder",
                                   None, rand_dt(TODAY - dt.timedelta(days=5), TODAY), "SENT"))
bulk_insert("notification.notifications",
            ["notification_id", "customer_id", "channel_code", "notification_type", "content_reference",
             "related_transaction_id", "sent_at", "delivery_status"], notif_rows + reminder_rows)
conn.commit()
print(f"[{dt.datetime.now()-t0}] {len(notif_rows) + len(reminder_rows)} notifications loaded")

# ---------------------------------------------------------------------------
# general_ledger.gl_periods
# ---------------------------------------------------------------------------
period_rows = []
d = dt.date(2024, 1, 1)
while d <= TODAY:
    pend = (d.replace(day=1) + dt.timedelta(days=32)).replace(day=1) - dt.timedelta(days=1)
    period_rows.append((nid("periods"), d.strftime("%Y-%m"), d, pend, "CLOSED" if pend < TODAY.replace(day=1) else "OPEN"))
    d = (d.replace(day=1) + dt.timedelta(days=32)).replace(day=1)
bulk_insert("general_ledger.gl_periods", ["period_id", "period_code", "start_date", "end_date", "status"], period_rows)

# ---------------------------------------------------------------------------
# payments.standing_instructions
# ---------------------------------------------------------------------------
si_rows = []
for aid in all_open_accounts:
    if account_product[aid] in TXN_DEPOSIT_PRODUCTS and random.random() < 0.22:
        si_rows.append((nid("standing"), aid, None, round(random.uniform(1000, 20000), 2),
                         random.choice(["WEEKLY", "MONTHLY"]),
                         TODAY + dt.timedelta(days=random.randint(1, 28)), "ACTIVE"))
bulk_insert("payments.standing_instructions",
            ["instruction_id", "account_id", "beneficiary_id", "amount", "frequency", "next_run_date", "status"],
            si_rows)

# ---------------------------------------------------------------------------
# audit.audit_logs — illustrative sample tied to real actions, plus a batch
# marker for this synthetic load itself
# ---------------------------------------------------------------------------
audit_rows = []
load_ts = dt.datetime.now()
for appid, appnum, cid, pid, ramt, rten, adate, astatus, ddate, dby, rreason, apayload in app_rows:
    if astatus in ("APPROVED", "REJECTED") and ddate:
        audit_rows.append((nid("audit"), "lending.loan_applications", appid, "UPDATE",
                            f"EMP-{dby:05d}" if dby else "SYSTEM", ddate,
                            psycopg2.extras.Json({"status": "UNDER_REVIEW"}), psycopg2.extras.Json({"status": astatus})))
for rp in risk_rows:
    rpid, cid, cat, basis, assigned_by, assigned_at, nrd = rp
    audit_rows.append((nid("audit"), "core.customer_risk_profile", rpid, "INSERT", f"EMP-{assigned_by:05d}",
                        assigned_at, None, psycopg2.extras.Json({"risk_category": cat})))
for wo in writeoff_rows:
    woid, loanid, wodate, woamt, approved_by, reason = wo
    audit_rows.append((nid("audit"), "lending.write_off", woid, "INSERT", f"EMP-{approved_by:05d}" if approved_by else "SYSTEM",
                        dt.datetime.combine(wodate, dt.time(15, 0)), None,
                        psycopg2.extras.Json({"loan_id": loanid, "write_off_amount": float(woamt)})))
audit_rows.append((nid("audit"), "ALL_TABLES", 0, "INSERT", "SYSTEM_BATCH_LOAD", load_ts, None,
                    psycopg2.extras.Json({"note": "Initial synthetic data generation run", "seed": SEED})))
bulk_insert("audit.audit_logs",
            ["audit_id", "table_name", "record_id", "action", "changed_by", "changed_at", "old_value", "new_value"],
            audit_rows)

conn.commit()
print(f"[{dt.datetime.now()-t0}] {len(period_rows)} GL periods, {len(si_rows)} standing instructions, {len(audit_rows)} audit log rows loaded")

# ---------------------------------------------------------------------------
# Fix sequences so future application inserts continue from the right id
# ---------------------------------------------------------------------------
SEQ_TABLES = [
    ("master.holiday_calendar", "holiday_id"), ("master.exchange_rates", "rate_id"),
    ("master.interest_rate_index", "index_id"), ("master.products", "product_id"),
    ("master.sanctions_watchlist", "watchlist_entry_id"), ("master.economic_indicators", "indicator_id"),
    ("core.branches", "branch_id"), ("core.atms", "atm_id"), ("core.employees", "employee_id"),
    ("core.customers", "customer_id"), ("core.customer_addresses", "address_id"),
    ("core.customer_contacts", "contact_id"), ("core.customer_employment", "employment_id"),
    ("core.customer_income", "income_id"), ("core.customer_documents", "document_id"),
    ("core.customer_kyc", "kyc_id"), ("core.customer_risk_profile", "risk_profile_id"),
    ("core.accounts", "account_id"), ("core.beneficiaries", "beneficiary_id"), ("core.cards", "card_id"),
    ("core.complaints", "complaint_id"), ("security.registered_devices", "device_id"),
    ("security.login_sessions", "session_id"), ("security.security_actions", "action_id"),
    ("security.watchlist_screenings", "screening_id"), ("payments.transactions", "transaction_id"),
    ("payments.standing_instructions", "instruction_id"), ("deposits.term_deposits", "term_deposit_id"),
    ("deposits.deposit_interest_postings", "posting_id"), ("lending.loan_applications", "application_id"),
    ("lending.loans", "loan_id"), ("lending.loan_guarantors", "guarantor_id"),
    ("lending.collateral", "collateral_id"), ("lending.repayment_schedule", "schedule_id"),
    ("lending.loan_payments", "payment_id"), ("lending.collections", "collection_case_id"),
    ("lending.recovery", "recovery_id"), ("lending.write_off", "write_off_id"),
    ("general_ledger.chart_of_accounts", "gl_account_id"), ("general_ledger.gl_mapping", "mapping_id"),
    ("general_ledger.journal_entries", "entry_id"), ("general_ledger.gl_periods", "period_id"),
    ("audit.audit_logs", "audit_id"), ("notification.notifications", "notification_id"),
]
for table, pk in SEQ_TABLES:
    fix_sequence(table, pk)
conn.commit()
print(f"[{dt.datetime.now()-t0}] sequences synced for {len(SEQ_TABLES)} tables")

# ---------------------------------------------------------------------------
# Verification summary
# ---------------------------------------------------------------------------
cur.execute("""
    SELECT table_schema, table_name FROM information_schema.tables
    WHERE table_schema IN ('core','master','payments','deposits','lending','general_ledger','security','audit','notification')
    ORDER BY table_schema, table_name
""")
print("\n== Row counts ==")
total = 0
for schema, table in cur.fetchall():
    cur.execute(f"SELECT count(*) FROM {schema}.{table}")
    n = cur.fetchone()[0]
    total += n
    print(f"  {schema}.{table:<30} {n:>10,}")
print(f"  {'TOTAL':<41} {total:>10,}")

cur.execute("SELECT SUM(CASE WHEN debit_credit='D' THEN amount ELSE -amount END) FROM general_ledger.journal_entries")
imbalance = cur.fetchone()[0]
print(f"\nGL debit/credit imbalance (should be 0.00): {imbalance}")

cur.execute("SELECT COUNT(*) FROM core.accounts WHERE ledger_balance <> available_balance")
print(f"Accounts where ledger_balance != available_balance (expected 0, no holds modeled): {cur.fetchone()[0]}")

cur.close()
conn.close()
print(f"\nDone in {dt.datetime.now()-t0}")
