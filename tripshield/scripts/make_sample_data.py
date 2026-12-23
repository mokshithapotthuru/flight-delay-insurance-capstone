"""Create the small sample data files TripShield uses for local demos.

- data/airlines.csv          : airline code -> name (same as Kaggle airlines.csv)
- data/plans_history.csv     : plan versions (SCD Type 2 view, matches the data project)
- data/flights_sample.csv    : STAND-IN flights with Kaggle column names (January 2015)
- data/gold_payout_sample.csv: STAND-IN copy of the Gold payout-eligibility table

Replace flights_sample.csv with the real Kaggle sample and gold_payout_sample.csv
with an export of gold.payout_eligibility from Databricks before presenting.
Standard library only; seeded so reruns give the same files.

Run:  python scripts/make_sample_data.py
"""
import csv
import random
from datetime import date, timedelta
from pathlib import Path

random.seed(42)
DATA = Path(__file__).resolve().parent.parent / "data"
DATA.mkdir(exist_ok=True)

AIRLINES = [
    ("UA", "United Air Lines Inc."), ("AA", "American Airlines Inc."),
    ("US", "US Airways Inc."), ("F9", "Frontier Airlines Inc."),
    ("B6", "JetBlue Airways"), ("OO", "Skywest Airlines Inc."),
    ("AS", "Alaska Airlines Inc."), ("NK", "Spirit Air Lines"),
    ("WN", "Southwest Airlines Co."), ("DL", "Delta Air Lines Inc."),
    ("EV", "Atlantic Southeast Airlines"), ("HA", "Hawaiian Airlines Inc."),
    ("MQ", "American Eagle Airlines Inc."), ("VX", "Virgin America"),
]
AIRPORTS = ["ATL", "ORD", "DFW", "LAX", "DEN", "SFO", "JFK", "SEA", "LAS", "BOS", "MIA", "PHX"]

PLANS = [  # plan_id, name, threshold, payout_usd, valid_from, valid_to, is_current
    ("PL01", "BASIC", 180, 40, "2014-12-01", "9999-12-31", True),
    ("PL02", "STANDARD", 180, 60, "2014-12-01", "2015-01-09", False),
    ("PL02", "STANDARD", 120, 60, "2015-01-10", "9999-12-31", True),
    ("PL03", "PREMIUM", 120, 100, "2014-12-01", "9999-12-31", True),
]


def write(name, header, rows):
    with open(DATA / name, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    print(f"wrote {name}: {len(rows)} rows")


def threshold_for(plan_id, purchase):
    for pid, _, thr, pay, vf, vt, _ in PLANS:
        if pid == plan_id and vf <= purchase.isoformat() <= vt:
            return thr, pay
    raise ValueError(plan_id)


def main():
    write("airlines.csv", ["IATA_CODE", "AIRLINE"], AIRLINES)
    write("plans_history.csv",
          ["plan_id", "plan_name", "threshold_minutes", "payout_amount_usd", "valid_from", "valid_to", "is_current"],
          PLANS)

    # --- flights: weighted so delays/cancellations are not rare (like the data project sample)
    flights = []
    used = set()
    while len(flights) < 300:
        code = random.choice(AIRLINES)[0]
        num = random.randint(100, 2999)
        day = random.randint(1, 31)
        o, d = random.sample(AIRPORTS, 2)
        if (code, num, day) in used:
            continue
        used.add((code, num, day))
        sched = random.choice([600, 745, 930, 1115, 1320, 1505, 1650, 1840, 2015, 2200])
        r = random.random()
        cancelled = 1 if r < 0.08 else 0
        reason = random.choice(["A", "B", "C"]) if cancelled else ""
        if cancelled:
            delay = ""
        elif r < 0.30:
            delay = random.randint(120, 400)
        elif r < 0.55:
            delay = random.randint(15, 119)
        else:
            delay = random.randint(-10, 14)
        flights.append([2015, 1, day, code, num, o, d, sched, delay, cancelled, reason])
    flights.sort(key=lambda x: (x[2], x[3], x[4]))
    write("flights_sample.csv",
          ["YEAR", "MONTH", "DAY", "AIRLINE", "FLIGHT_NUMBER", "ORIGIN_AIRPORT", "DESTINATION_AIRPORT",
           "SCHEDULED_DEPARTURE", "DEPARTURE_DELAY", "CANCELLED", "CANCELLATION_REASON"], flights)

    # --- gold payout eligibility sample: one policy per flight for the first 200 flights
    gold = []
    for i, f in enumerate(flights[:200], start=1):
        yr, mo, day, code, num, o, _, _, delay, canc, _ = f
        travel = date(yr, mo, day)
        flight_key = f"{code}_{num}_{travel:%Y%m%d}_{o}"
        plan_id = random.choice(["PL01", "PL02", "PL03"])
        lead = random.choice([-1, 0, 1, 2, 3, 5, 7, 10, 14, 21, 30])
        purchase = travel - timedelta(days=lead)
        status = "CANCELLED" if random.random() < 0.05 else "ACTIVE"
        currency = random.choice(["USD", "EUR", "INR"])
        thr, pay = threshold_for(plan_id, purchase)
        delay_v = None if delay == "" else int(delay)
        if status != "ACTIVE":
            ok, why = False, "Policy status is CANCELLED"
        elif purchase >= travel:
            ok, why = False, "Policy bought on or after the flight date"
        elif canc == 1:
            ok, why = True, "Flight was cancelled"
        elif delay_v is not None and delay_v >= thr:
            ok, why = True, f"Departure delay {delay_v} min >= plan threshold {thr} min"
        else:
            ok, why = False, f"Departure delay {delay_v} min is below plan threshold {thr} min"
        if ok:
            paid = random.random() > 0.05
            paid_date = (travel + timedelta(days=random.randint(2, 9))).isoformat() if paid else ""
            recon = "PAID" if paid else "ELIGIBLE_NOT_PAID"
        else:
            paid_date, recon = "", "NOT_ELIGIBLE"
        gold.append([f"POL{i:05d}", f"CUST{random.randint(1, 3000):05d}", flight_key, plan_id,
                     purchase.isoformat(), travel.isoformat(), status, currency, thr,
                     "" if delay_v is None else delay_v, canc, ok, why,
                     pay if ok else 0, paid_date, recon])
    write("gold_payout_sample.csv",
          ["policy_id", "customer_id", "flight_key", "plan_id", "purchase_date", "travel_date", "status",
           "currency", "threshold_applied", "departure_delay", "cancelled", "is_eligible", "reason",
           "payout_due_usd", "paid_date", "recon_status"], gold)

    # --- exchange rates to INR, one row per currency per day, 1 Dec 2014 - 31 Jan 2015
    # Same columns as exchange_rates.csv in the data project. Synthetic, close to real levels
    # (USD about 61.5-63.5 INR, EUR falling from about 77 to 71 INR in January 2015).
    rr = random.Random(7)  # separate generator so the files above do not change
    usd, eur, rates = 61.9, 77.0, []
    d = date(2014, 12, 1)
    while d <= date(2015, 1, 31):
        usd = min(max(usd + rr.uniform(-0.18, 0.2), 61.4), 63.6)
        eur = min(max(eur + rr.uniform(-0.25, 0.12) - (0.06 if d.month == 1 else 0), 70.5), 77.8)
        for cur, rate in (("USD", usd), ("EUR", eur), ("INR", 1.0)):
            rates.append([d.isoformat(), cur, round(rate, 4)])
        d += timedelta(days=1)
    write("exchange_rates.csv", ["rate_date", "currency", "rate_to_inr"], rates)


if __name__ == "__main__":
    main()
