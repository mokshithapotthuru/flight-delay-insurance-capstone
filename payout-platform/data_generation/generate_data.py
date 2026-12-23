"""Generate the Flight Delay Insurance dataset (Insurance_Dataset).

Flights are real (Kaggle "2015 Flight Delays and Cancellations", US DOT, CC0) when you pass
--flights; otherwise a stand-in flights.csv with the same 31 Kaggle columns is generated.
Everything else (policies, plans, payouts, exchange rates) is synthetic, with the data
problems from the dataset guide built in on purpose so the Silver layer has work to do.

Usage:
    python generate_data.py                          # stand-in flights
    python generate_data.py --flights flights.csv    # real Kaggle flights.csv (all of 2015)
    python generate_data.py --out ../data --seed 42

Standard library only (no pandas needed). Seeded: the same inputs always give the same files.

Output files (in --out):
    flights.csv            1,500 January 2015 flights (weighted towards delays/cancellations)
    airlines.csv           airline code -> name
    policies_batch1.csv    first load of policies         (5,111 rows)
    policies_batch2.csv    later purchases (incremental)  (3,049 rows)
    plans_batch1.csv       starting plan rules (3 rows)
    plans_batch2.csv       updated rules, STANDARD 180 -> 120 min on 10 Jan 2015 (SCD Type 2)
    payouts.csv            payments made (~1,300 rows, with planted errors)
    exchange_rates.csv     daily USD/EUR/INR to INR, 1 Dec 2014 - 31 Jan 2015 (186 rows)
    expected_results.json  the counts the pipeline should reproduce (used by validation)
"""
import argparse
import csv
import json
import random
from datetime import date, timedelta
from pathlib import Path

KAGGLE_COLUMNS = [
    "YEAR", "MONTH", "DAY", "DAY_OF_WEEK", "AIRLINE", "FLIGHT_NUMBER", "TAIL_NUMBER",
    "ORIGIN_AIRPORT", "DESTINATION_AIRPORT", "SCHEDULED_DEPARTURE", "DEPARTURE_TIME",
    "DEPARTURE_DELAY", "TAXI_OUT", "WHEELS_OFF", "SCHEDULED_TIME", "ELAPSED_TIME", "AIR_TIME",
    "DISTANCE", "WHEELS_ON", "TAXI_IN", "SCHEDULED_ARRIVAL", "ARRIVAL_TIME", "ARRIVAL_DELAY",
    "DIVERTED", "CANCELLED", "CANCELLATION_REASON", "AIR_SYSTEM_DELAY", "SECURITY_DELAY",
    "AIRLINE_DELAY", "LATE_AIRCRAFT_DELAY", "WEATHER_DELAY",
]
AIRLINES = [
    ("UA", "United Air Lines Inc."), ("AA", "American Airlines Inc."), ("US", "US Airways Inc."),
    ("F9", "Frontier Airlines Inc."), ("B6", "JetBlue Airways"), ("OO", "Skywest Airlines Inc."),
    ("AS", "Alaska Airlines Inc."), ("NK", "Spirit Air Lines"), ("WN", "Southwest Airlines Co."),
    ("DL", "Delta Air Lines Inc."), ("EV", "Atlantic Southeast Airlines"),
    ("HA", "Hawaiian Airlines Inc."), ("MQ", "American Eagle Airlines Inc."), ("VX", "Virgin America"),
]
AIRPORTS = {  # code: (approx distance class)
    "ATL": 1, "ORD": 1, "DFW": 1, "LAX": 2, "DEN": 1, "SFO": 2, "JFK": 2, "SEA": 2, "LAS": 2,
    "BOS": 2, "MIA": 2, "PHX": 1, "IAH": 1, "MSP": 1, "DTW": 1, "CLT": 1,
}

# Sample sizes (dataset guide): 1,500 flights, 8,000 unique policies + 160 duplicates.
N_FLIGHTS = 1500
FLIGHT_MIX = {"cancelled": 100, "delay_180": 118, "delay_120": 96, "normal": 1186}
N_POLICIES = 8000
N_DUPLICATES = 160
BATCH1_ROWS = 5111                     # batch 2 gets the remaining 3,049 rows
NULLS = {"premium": 164, "currency": 120, "status": 84, "customer_id": 40}
N_BOUGHT_AFTER = 80                    # about 1%
N_CANCELLED_STATUS = 240               # policies the customer cancelled
N_ELIGIBLE_NOT_PAID = 36
N_PAID_NOT_ELIGIBLE = 38
N_PAID_TWICE = 21

RULE_CHANGE = date(2015, 1, 10)
PLANS_V1 = [("PL01", "BASIC", 180, 40), ("PL02", "STANDARD", 180, 60), ("PL03", "PREMIUM", 120, 100)]
PLANS_V2 = [("PL01", "BASIC", 180, 40), ("PL02", "STANDARD", 120, 60), ("PL03", "PREMIUM", 120, 100)]
PLAN_WEIGHTS = {"PL01": 0.40, "PL02": 0.35, "PL03": 0.25}
PREMIUM_USD = {"PL01": (6.0, 9.0), "PL02": (9.0, 13.0), "PL03": (14.0, 19.0)}
RATE_START, RATE_END = date(2014, 12, 1), date(2015, 1, 31)
DATE_FORMATS = ["%Y-%m-%d", "%d-%m-%Y", "%m/%d/%Y"]   # ISO, day-first, US


# ----------------------------------------------------------------------------- helpers
def hhmm(minutes_after_midnight: int) -> str:
    m = minutes_after_midnight % 1440
    return f"{m // 60:02d}{m % 60:02d}"


def to_minutes(hhmm_value) -> int:
    v = int(float(hhmm_value))
    return (v // 100) * 60 + v % 100


def flight_key(row) -> str:
    d = date(int(row["YEAR"]), int(row["MONTH"]), int(row["DAY"]))
    return f"{row['AIRLINE']}_{int(row['FLIGHT_NUMBER'])}_{d:%Y%m%d}_{row['ORIGIN_AIRPORT']}"


def category(row) -> str:
    if str(row.get("CANCELLED", "0")).strip() in ("1", "1.0"):
        return "cancelled"
    try:
        d = float(row["DEPARTURE_DELAY"])
    except (TypeError, ValueError):
        return "normal"
    return "delay_180" if d >= 180 else "delay_120" if d >= 120 else "normal"


def write_csv(path: Path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    print(f"  {path.name:<22} {len(rows):>6,} rows")


# ----------------------------------------------------------------------------- flights
def standin_flights(rng: random.Random):
    """Synthetic January 2015 flights with Kaggle's 31 columns."""
    rows, keys = [], set()
    for cat, n in FLIGHT_MIX.items():
        made = 0
        while made < n:
            code = rng.choice(AIRLINES)[0]
            num = rng.randint(100, 5999)
            day = rng.randint(1, 31)
            o, d = rng.sample(sorted(AIRPORTS), 2)
            k = f"{code}_{num}_2015{1:02d}{day:02d}_{o}"
            if k in keys:
                continue
            keys.add(k)
            made += 1
            sched_dep = rng.choice(range(360, 1380, 5))
            sched_time = rng.randint(70, 330)
            distance = int(sched_time * rng.uniform(6.5, 8.0))
            row = dict.fromkeys(KAGGLE_COLUMNS, "")
            row.update(YEAR=2015, MONTH=1, DAY=day, DAY_OF_WEEK=date(2015, 1, day).isoweekday(),
                       AIRLINE=code, FLIGHT_NUMBER=num, TAIL_NUMBER=f"N{rng.randint(100, 999)}{rng.choice('ABCDEFGHJK')}{rng.choice('ABCDEFGHJK')}",
                       ORIGIN_AIRPORT=o, DESTINATION_AIRPORT=d, SCHEDULED_DEPARTURE=hhmm(sched_dep),
                       SCHEDULED_TIME=sched_time, DISTANCE=distance,
                       SCHEDULED_ARRIVAL=hhmm(sched_dep + sched_time), DIVERTED=0, CANCELLED=0)
            if cat == "cancelled":
                row.update(CANCELLED=1, CANCELLATION_REASON=rng.choices("ABC", [0.35, 0.5, 0.15])[0])
            else:
                delay = {"delay_180": rng.randint(180, 480), "delay_120": rng.randint(120, 179),
                         "normal": rng.choice([rng.randint(-12, 14)] * 6 + [rng.randint(15, 119)] * 4)}[cat]
                taxi_out, taxi_in = rng.randint(8, 30), rng.randint(3, 12)
                air = max(sched_time - taxi_out - taxi_in + rng.randint(-15, 10), 30)
                elapsed = taxi_out + air + taxi_in
                dep = sched_dep + delay
                arr_delay = delay + (elapsed - sched_time)
                row.update(DEPARTURE_TIME=hhmm(dep), DEPARTURE_DELAY=delay, TAXI_OUT=taxi_out,
                           WHEELS_OFF=hhmm(dep + taxi_out), ELAPSED_TIME=elapsed, AIR_TIME=air,
                           WHEELS_ON=hhmm(dep + taxi_out + air), TAXI_IN=taxi_in,
                           ARRIVAL_TIME=hhmm(dep + elapsed), ARRIVAL_DELAY=arr_delay)
                if arr_delay >= 15:  # delay causes, as in the BTS data
                    parts = [rng.random() for _ in range(5)]
                    s = sum(parts)
                    split = [int(arr_delay * p / s) for p in parts]
                    split[2] += arr_delay - sum(split)
                    for col, v in zip(["AIR_SYSTEM_DELAY", "SECURITY_DELAY", "AIRLINE_DELAY",
                                       "LATE_AIRCRAFT_DELAY", "WEATHER_DELAY"], split):
                        row[col] = v
            rows.append(row)
    rows.sort(key=lambda r: (int(r["DAY"]), to_minutes(r["SCHEDULED_DEPARTURE"])))
    return rows


def sample_kaggle_flights(path: Path, rng: random.Random):
    """January 2015 only, weighted sample so payouts are not too rare."""
    buckets = {k: [] for k in FLIGHT_MIX}
    seen = set()
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["YEAR"] != "2015" or row["MONTH"] != "1":
                continue
            if not row["ORIGIN_AIRPORT"].isalpha():   # skip the numeric airport codes
                continue
            k = flight_key(row)
            if k in seen:
                continue
            seen.add(k)
            buckets[category(row)].append(row)
    rows = []
    for cat, n in FLIGHT_MIX.items():
        pool = buckets[cat]
        if len(pool) < n:
            raise SystemExit(f"Only {len(pool)} '{cat}' flights in January; need {n}.")
        rows += rng.sample(pool, n)
    rows.sort(key=lambda r: (int(r["DAY"]), to_minutes(r["SCHEDULED_DEPARTURE"])))
    return rows


# ----------------------------------------------------------------------------- exchange rates
def exchange_rates():
    """Same generator and seed as TripShield's data/exchange_rates.csv, so both match."""
    rr = random.Random(7)
    usd, eur, rows = 61.9, 77.0, []
    d = RATE_START
    while d <= RATE_END:
        usd = min(max(usd + rr.uniform(-0.18, 0.2), 61.4), 63.6)
        eur = min(max(eur + rr.uniform(-0.25, 0.12) - (0.06 if d.month == 1 else 0), 70.5), 77.8)
        for cur, rate in (("USD", usd), ("EUR", eur), ("INR", 1.0)):
            rows.append([d.isoformat(), cur, round(rate, 4)])
        d += timedelta(days=1)
    return rows


# ----------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--flights", type=Path, help="Kaggle flights.csv (optional)")
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parent.parent / "data")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()
    rng = random.Random(args.seed)
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    print(f"Writing to {out}")

    # flights
    flights = sample_kaggle_flights(args.flights, rng) if args.flights else standin_flights(rng)
    write_csv(out / "flights.csv", KAGGLE_COLUMNS, [[r.get(c, "") for c in KAGGLE_COLUMNS] for r in flights])
    write_csv(out / "airlines.csv", ["IATA_CODE", "AIRLINE"], AIRLINES)
    fl = {}
    for r in flights:
        fl[flight_key(r)] = {
            "date": date(int(r["YEAR"]), int(r["MONTH"]), int(r["DAY"])),
            "cancelled": category(r) == "cancelled",
            "delay": None if category(r) == "cancelled" or r["DEPARTURE_DELAY"] in ("", None) else float(r["DEPARTURE_DELAY"]),
        }
    fkeys = list(fl)

    # plans (SCD Type 2 source)
    write_csv(out / "plans_batch1.csv", ["plan_id", "plan_name", "threshold_minutes", "payout_amount_usd", "last_updated"],
              [[*p, "2014-12-01"] for p in PLANS_V1])
    write_csv(out / "plans_batch2.csv", ["plan_id", "plan_name", "threshold_minutes", "payout_amount_usd", "last_updated"],
              [[*p, "2014-12-01" if p == PLANS_V1[i] else RULE_CHANGE.isoformat()] for i, p in enumerate(PLANS_V2)])

    def threshold(plan_id, purchase):
        versions = PLANS_V2 if purchase >= RULE_CHANGE else PLANS_V1
        return next((t, pay) for pid, _, t, pay in versions if pid == plan_id)

    # exchange rates
    rates_rows = exchange_rates()
    write_csv(out / "exchange_rates.csv", ["rate_date", "currency", "rate_to_inr"], rates_rows)
    rate = {(r[0], r[1]): r[2] for r in rates_rows}

    def rate_on(cur, d):
        d = min(max(d, RATE_START), RATE_END)
        return rate[(d.isoformat(), cur)]

    # ---------------- policies (clean truth first)
    disrupted = lambda k: fl[k]["cancelled"] or (fl[k]["delay"] or 0) >= 120
    policies = []
    after_ids = set(rng.sample(range(N_POLICIES), N_BOUGHT_AFTER))
    cancelled_ids = set(rng.sample(sorted(set(range(N_POLICIES)) - after_ids), N_CANCELLED_STATUS))
    for i in range(N_POLICIES):
        k = rng.choice(fkeys)
        travel = fl[k]["date"]
        plan = rng.choices(list(PLAN_WEIGHTS), list(PLAN_WEIGHTS.values()))[0]
        max_lead = (travel - RATE_START).days
        if i in after_ids:
            purchase = travel + timedelta(days=rng.randint(1, 3))
        else:
            # last-minute buyers are more common on flights that end up disrupted (use case 10)
            last_minute = rng.random() < (0.38 if disrupted(k) else 0.16)
            lead = rng.randint(1, 3) if last_minute else rng.randint(4, 45)
            purchase = travel - timedelta(days=max(1, min(lead, max_lead)))
        currency = rng.choices(["USD", "INR", "EUR"], [0.4, 0.4, 0.2])[0]
        lo, hi = PREMIUM_USD[plan]
        usd = rng.uniform(lo, hi)
        prem = usd * rate_on("USD", purchase) / rate_on(currency, purchase)
        prem = round(prem) if currency == "INR" else round(prem, 2)
        policies.append({
            "policy_id": f"POL{i + 1:06d}", "customer_id": f"CUST{rng.randint(1, 5200):05d}",
            "flight_key": k, "plan_id": plan, "purchase_date": purchase, "travel_date": travel,
            "premium": prem, "currency": currency,
            "status": "CANCELLED" if i in cancelled_ids else "ACTIVE",
        })

    # ---------------- plant nulls (on distinct policies per column)
    null_sets = {}
    for col, n in NULLS.items():
        null_sets[col] = set(rng.sample(range(N_POLICIES), n))
        for idx in null_sets[col]:
            policies[idx][col] = None
    # status null on a CANCELLED policy would hide it; keep it simple: nulled status is unknown

    # ---------------- eligibility, judged exactly as the Gold layer will see the data
    def eligible(p):
        if p["status"] != "ACTIVE":
            return False
        if not p["purchase_date"] < p["travel_date"]:
            return False
        f = fl[p["flight_key"]]
        thr, _ = threshold(p["plan_id"], p["purchase_date"])
        return f["cancelled"] or (f["delay"] is not None and f["delay"] >= thr)

    elig = [p for p in policies if eligible(p)]

    # ---------------- payouts with planted errors
    unpaid = set(p["policy_id"] for p in rng.sample(elig, N_ELIGIBLE_NOT_PAID))
    paid = [p for p in elig if p["policy_id"] not in unpaid]

    def qualifying_flight(p, thr=None):
        f = fl[p["flight_key"]]
        thr = thr if thr is not None else threshold(p["plan_id"], p["purchase_date"])[0]
        return f["cancelled"] or (f["delay"] is not None and f["delay"] >= thr)

    not_elig = [p for p in policies if not eligible(p)]
    # Most realistic error: old STANDARD policies paid with the NEW 120-minute rule (SCD bug)
    scd_bug = [p for p in not_elig if p["plan_id"] == "PL02" and p["status"] == "ACTIVE"
               and p["purchase_date"] < RULE_CHANGE and p["purchase_date"] < p["travel_date"]
               and qualifying_flight(p, thr=120)]
    after_bug = [p for p in not_elig if p["purchase_date"] >= p["travel_date"] and qualifying_flight(p, thr=120)]
    status_bug = [p for p in not_elig if p["status"] in ("CANCELLED", None) and qualifying_flight(p)]
    wrong = rng.sample(scd_bug, min(24, len(scd_bug)))
    wrong += rng.sample(after_bug, min(8, len(after_bug)))
    rest = [p for p in status_bug if p not in wrong]
    wrong += rng.sample(rest, N_PAID_NOT_ELIGIBLE - len(wrong))
    twice = rng.sample(paid, N_PAID_TWICE)

    def payout_row(p, paid_date):
        _, usd = threshold(p["plan_id"], p["purchase_date"])
        if p in wrong and p["plan_id"] == "PL02":
            usd = 60
        cur = p["currency"] or "USD"
        amt = usd * rate_on("USD", p["travel_date"]) / rate_on(cur, p["travel_date"])
        return [p["policy_id"], round(amt, 2), cur, paid_date.isoformat(), "PAID"]

    def turnaround():
        r = rng.random()
        return rng.randint(2, 7) if r < 0.70 else rng.randint(8, 14) if r < 0.95 else rng.randint(15, 30)

    payout_rows = []
    for p in paid + wrong:
        payout_rows.append(payout_row(p, p["travel_date"] + timedelta(days=turnaround())))
    for p in twice:
        first = next(r for r in payout_rows if r[0] == p["policy_id"])
        second = date.fromisoformat(first[3]) + timedelta(days=rng.randint(1, 6))
        payout_rows.append(payout_row(p, second))
    payout_rows.sort(key=lambda r: (r[3], r[0]))
    payout_rows = [[f"PAY{i + 1:06d}", *r] for i, r in enumerate(payout_rows)]
    write_csv(out / "payouts.csv", ["payout_id", "policy_id", "payout_amount", "currency", "paid_date", "payout_status"],
              payout_rows)

    # ---------------- duplicates and mixed date formats
    clean_idx = [i for i in range(N_POLICIES) if not any(i in s for s in null_sets.values())]
    dup_idx = rng.sample(clean_idx, N_DUPLICATES)

    def fmt(d):
        return d.strftime(rng.choice(DATE_FORMATS))

    def raw(p, sort_shift=0):
        return {"_sort": p["purchase_date"] + timedelta(days=sort_shift), "row": [
            p["policy_id"], p["customer_id"] or "", p["flight_key"], p["plan_id"],
            fmt(p["purchase_date"]), fmt(p["travel_date"]),
            "" if p["premium"] is None else p["premium"], p["currency"] or "", p["status"] or ""]}

    rows = [raw(p) for p in policies]
    for n, i in enumerate(dup_idx):
        r = raw(policies[i], sort_shift=rng.randint(0, 20))
        if n % 2 == 0:  # half are exact copies of the original row
            r["row"] = list(rows[i]["row"])
        rows.append(r)
    rows.sort(key=lambda r: (r["_sort"], r["row"][0]))
    header = ["policy_id", "customer_id", "flight_key", "plan_id", "purchase_date", "travel_date",
              "premium", "currency", "status"]
    write_csv(out / "policies_batch1.csv", header, [r["row"] for r in rows[:BATCH1_ROWS]])
    write_csv(out / "policies_batch2.csv", header, [r["row"] for r in rows[BATCH1_ROWS:]])

    # ---------------- expected results for validation
    b1_ids = {r["row"][0] for r in rows[:BATCH1_ROWS]}
    b2_ids = {r["row"][0] for r in rows[BATCH1_ROWS:]}
    by_plan = {pid: sum(1 for p in elig if p["plan_id"] == pid) for pid in PLAN_WEIGHTS}
    expected = {
        "source": "kaggle" if args.flights else "stand-in",
        "seed": args.seed,
        "rows": {"flights": len(flights), "policies_batch1": BATCH1_ROWS, "policies_batch2": len(rows) - BATCH1_ROWS,
                 "payouts": len(payout_rows), "exchange_rates": len(rates_rows), "plans_batch1": 3, "plans_batch2": 3},
        "policies": {"raw_rows": len(rows), "unique_policies": N_POLICIES, "duplicate_rows": N_DUPLICATES,
                     "unique_in_batch1": len(b1_ids), "new_in_batch2": len(b2_ids - b1_ids),
                     "batch2_updates_of_batch1": len(b2_ids & b1_ids)},
        "nulls_unique_policies": NULLS,
        "bought_after_flight": N_BOUGHT_AFTER,
        "cancelled_status": N_CANCELLED_STATUS - len(null_sets["status"] & cancelled_ids),
        "eligible_policies": len(elig),
        "eligible_by_plan": by_plan,
        "reconciliation": {"eligible_not_paid": N_ELIGIBLE_NOT_PAID, "paid_not_eligible": N_PAID_NOT_ELIGIBLE,
                           "paid_twice": N_PAID_TWICE},
        "flights": {k: v for k, v in FLIGHT_MIX.items()},
        "scd2": {"plan_versions": 4, "rule_change": RULE_CHANGE.isoformat()},
    }
    (out / "expected_results.json").write_text(json.dumps(expected, indent=2), encoding="utf-8")
    print("  expected_results.json")
    print(f"\nEligible policies: {len(elig):,}   Payout rows: {len(payout_rows):,}")


if __name__ == "__main__":
    main()
