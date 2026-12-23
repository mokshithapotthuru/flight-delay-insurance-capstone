"""Reference implementation of the Silver and Gold rules in plain Python.

It reads ONLY the raw CSV files (as Bronze would), applies the same cleaning and payout
rules as the Databricks notebooks, prints the answer to each of the 10 business use cases,
and checks the results against data/expected_results.json written by the generator.

Purpose: prove the business logic is right before anyone spends Azure credit, and give the
numbers the Databricks run should reproduce. It is NOT a replacement for the notebooks.

Run:  python local_check/reference_pipeline.py          (writes local_check/expected_gold/*.csv)
"""
import csv
import json
import re
import statistics
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT = Path(__file__).resolve().parent / "expected_gold"


def read(name):
    with open(DATA / name, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def parse_date(s):
    """Same three formats the Silver notebook handles."""
    s = (s or "").strip()
    for pat, fmt in ((r"^\d{4}-\d{2}-\d{2}$", "%Y-%m-%d"), (r"^\d{2}-\d{2}-\d{4}$", "%d-%m-%Y"),
                     (r"^\d{2}/\d{2}/\d{4}$", "%m/%d/%Y")):
        if re.match(pat, s):
            return datetime.strptime(s, fmt).date()
    return None


def blank(v):
    return v is None or str(v).strip() == ""


def main():
    # ------------------------------------------------------------------ Bronze (raw)
    flights_raw = read("flights.csv")
    airlines = {r["IATA_CODE"]: r["AIRLINE"] for r in read("airlines.csv")}
    b1, b2 = read("policies_batch1.csv"), read("policies_batch2.csv")
    pol_raw = [dict(r, _batch=1, _order=i) for i, r in enumerate(b1)] + \
              [dict(r, _batch=2, _order=len(b1) + i) for i, r in enumerate(b2)]
    plans_files = [read("plans_batch1.csv"), read("plans_batch2.csv")]
    payouts_raw = read("payouts.csv")
    rates = {(r["rate_date"], r["currency"]): float(r["rate_to_inr"]) for r in read("exchange_rates.csv")}
    rate_dates = sorted({k[0] for k in rates})

    def rate_on(cur, d):
        iso = d.isoformat()
        cands = [x for x in rate_dates if x <= iso]
        rd = cands[-1] if cands else rate_dates[0]
        return rates[(rd, cur)]

    # ------------------------------------------------------------------ Silver: flights
    flights = {}
    for r in flights_raw:
        d = date(int(r["YEAR"]), int(r["MONTH"]), int(r["DAY"]))
        key = f"{r['AIRLINE']}_{int(r['FLIGHT_NUMBER'])}_{d:%Y%m%d}_{r['ORIGIN_AIRPORT']}"
        flights[key] = {"date": d, "airline": r["AIRLINE"], "route": f"{r['ORIGIN_AIRPORT']}-{r['DESTINATION_AIRPORT']}",
                        "cancelled": r["CANCELLED"] == "1",
                        "delay": None if blank(r["DEPARTURE_DELAY"]) else float(r["DEPARTURE_DELAY"])}

    # ------------------------------------------------------------------ Silver: plans SCD Type 2
    history = []  # plan_id, name, threshold, payout, valid_from, valid_to, is_current
    for batch in plans_files:  # processed in arrival order, like the MERGE in the notebook
        for r in sorted(batch, key=lambda x: x["last_updated"]):
            cur = next((h for h in history if h["plan_id"] == r["plan_id"] and h["is_current"]), None)
            attrs = (r["plan_name"], int(r["threshold_minutes"]), float(r["payout_amount_usd"]))
            if cur and (cur["plan_name"], cur["threshold"], cur["payout_usd"]) == attrs:
                continue
            start = date.fromisoformat(r["last_updated"])
            if cur:
                cur["valid_to"], cur["is_current"] = start - timedelta(days=1), False
            history.append({"plan_id": r["plan_id"], "plan_name": attrs[0], "threshold": attrs[1], "payout_usd": attrs[2],
                            "valid_from": start, "valid_to": date(9999, 12, 31), "is_current": True})

    def version(plan_id, d):
        return next((h for h in history if h["plan_id"] == plan_id and h["valid_from"] <= d <= h["valid_to"]), None)

    # ------------------------------------------------------------------ Silver: policies (incremental MERGE)
    silver = {}
    for r in pol_raw:  # batch 1 then batch 2; later rows win (MERGE on policy_id)
        currency = None if blank(r["currency"]) else r["currency"].strip().upper()
        purchase, travel = parse_date(r["purchase_date"]), parse_date(r["travel_date"])
        premium = None if blank(r["premium"]) else float(r["premium"])
        silver[r["policy_id"]] = {
            "policy_id": r["policy_id"], "customer_id": None if blank(r["customer_id"]) else r["customer_id"],
            "flight_key": r["flight_key"], "plan_id": r["plan_id"], "purchase_date": purchase, "travel_date": travel,
            "premium": premium, "currency": currency, "payout_currency": currency or "USD",
            "status": "UNKNOWN" if blank(r["status"]) else r["status"].strip().upper(),
            "premium_inr": None if premium is None or currency is None else premium * rate_on(currency, purchase),
        }
    policies = list(silver.values())

    # ------------------------------------------------------------------ Silver: payouts (kept as-is, flagged)
    pays_by_policy = defaultdict(list)
    for r in payouts_raw:
        pays_by_policy[r["policy_id"]].append({"amount": float(r["payout_amount"]), "currency": r["currency"],
                                               "paid_date": date.fromisoformat(r["paid_date"])})

    # ------------------------------------------------------------------ Gold 1 + 4: eligibility & reconciliation
    gold = []
    for p in policies:
        f = flights.get(p["flight_key"])
        v = version(p["plan_id"], p["purchase_date"])
        if f is None:
            ok, reason = False, "No matching flight record"
        elif p["status"] != "ACTIVE":
            ok, reason = False, f"Policy status is {p['status']}"
        elif not p["purchase_date"] < p["travel_date"]:
            ok, reason = False, "Bought on or after the flight date"
        elif f["cancelled"]:
            ok, reason = True, "Flight cancelled"
        elif f["delay"] is not None and f["delay"] >= v["threshold"]:
            ok, reason = True, f"Delay {f['delay']:.0f} min >= plan limit {v['threshold']} min"
        else:
            ok, reason = False, f"Delay {0 if f['delay'] is None else f['delay']:.0f} min < plan limit {v['threshold']} min"
        pays = pays_by_policy.get(p["policy_id"], [])
        due_usd = v["payout_usd"] if ok else 0.0
        rate_d = p["travel_date"]
        due_local = due_usd * rate_on("USD", rate_d) / rate_on(p["payout_currency"], rate_d)
        recon = ("PAID_TWICE" if ok and len(pays) > 1 else "PAID" if ok and pays else
                 "ELIGIBLE_NOT_PAID" if ok else "PAID_NOT_ELIGIBLE" if pays else "NOT_ELIGIBLE")
        first_paid = min((x["paid_date"] for x in pays), default=None)
        gold.append({**p, "threshold_applied": v["threshold"], "plan_name": v["plan_name"], "is_eligible": ok,
                     "reason": reason, "payout_due_usd": due_usd, "payout_due_local": round(due_local, 2),
                     "payout_due_inr": round(due_usd * rate_on("USD", rate_d), 2),
                     "payment_count": len(pays), "paid_inr": sum(x["amount"] * rate_on(x["currency"], rate_d) for x in pays),
                     "first_paid_date": first_paid, "recon_status": recon,
                     "lead_days": (p["travel_date"] - p["purchase_date"]).days,
                     "turnaround_days": (first_paid - p["travel_date"]).days if first_paid else None,
                     "delay": None if f is None else f["delay"], "cancelled": None if f is None else f["cancelled"]})

    # ------------------------------------------------------------------ results
    OUT.mkdir(exist_ok=True)
    results = {}

    def save(name, rows):
        if rows:
            with open(OUT / f"{name}.csv", "w", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, fieldnames=list(rows[0]))
                w.writeheader()
                w.writerows(rows)

    recon = Counter(g["recon_status"] for g in gold)
    elig = [g for g in gold if g["is_eligible"]]
    print("\n=== 1. Payout eligibility")
    print(f"eligible policies: {len(elig):,}   payout owed: ₹{sum(g['payout_due_inr'] for g in elig):,.0f}")
    for pid in ("PL01", "PL02", "PL03"):
        e = [g for g in elig if g["plan_id"] == pid]
        print(f"  {pid}: {len(e):,} eligible, {sum(g['payout_due_usd'] for g in e):,.0f} USD")
    results["eligible_policies"] = len(elig)
    results["eligible_by_plan"] = {pid: sum(1 for g in elig if g["plan_id"] == pid) for pid in ("PL01", "PL02", "PL03")}
    save("payout_eligibility", [{k: g[k] for k in ("policy_id", "plan_id", "plan_name", "purchase_date", "travel_date",
                                                   "status", "threshold_applied", "delay", "cancelled", "is_eligible",
                                                   "reason", "payout_due_usd", "payout_currency", "payout_due_local",
                                                   "payout_due_inr", "payment_count", "first_paid_date", "recon_status")}
                                for g in sorted(gold, key=lambda x: x["policy_id"])])

    print("\n=== 2. Delay hotspots (top 5 airlines by share delayed 2h+ or cancelled)")
    by_air = defaultdict(lambda: [0, 0, 0])
    for f in flights.values():
        a = by_air[f["airline"]]
        a[0] += 1
        a[1] += f["cancelled"]
        a[2] += (not f["cancelled"]) and (f["delay"] or 0) >= 120
    hot = sorted(by_air.items(), key=lambda kv: -(kv[1][1] + kv[1][2]) / kv[1][0])
    for code, (n, c, d) in hot[:5]:
        print(f"  {airlines.get(code, code):<30} {n:>4} flights  {c:>3} cancelled  {d:>3} delayed 2h+  ({(c + d) / n:.0%})")

    print("\n=== 3. Loss ratio by plan (premium imputed with plan median when missing)")
    med = {pid: statistics.median([g["premium_inr"] for g in gold if g["plan_id"] == pid and g["premium_inr"] is not None])
           for pid in ("PL01", "PL02", "PL03")}
    lr_rows = []
    for pid in ("PL01", "PL02", "PL03"):
        g_ = [g for g in gold if g["plan_id"] == pid and g["status"] != "CANCELLED"]
        prem = sum(g["premium_inr"] if g["premium_inr"] is not None else med[pid] for g in g_)
        paid = sum(g["paid_inr"] for g in gold if g["plan_id"] == pid)
        lr_rows.append({"plan_id": pid, "premium_inr": round(prem), "paid_inr": round(paid), "loss_ratio": round(paid / prem, 3)})
        print(f"  {pid}: premiums ₹{prem:,.0f}  paid ₹{paid:,.0f}  loss ratio {paid / prem:.2f}")
    results["loss_ratio"] = {r["plan_id"]: r["loss_ratio"] for r in lr_rows}
    save("loss_ratio_by_plan", lr_rows)

    print("\n=== 4. Payout reconciliation")
    for k in ("PAID", "PAID_TWICE", "ELIGIBLE_NOT_PAID", "PAID_NOT_ELIGIBLE", "NOT_ELIGIBLE"):
        print(f"  {k:<18} {recon[k]:>5,}")
    results["reconciliation"] = {"eligible_not_paid": recon["ELIGIBLE_NOT_PAID"],
                                 "paid_not_eligible": recon["PAID_NOT_ELIGIBLE"], "paid_twice": recon["PAID_TWICE"]}

    print("\n=== 5. Threshold scenario: every plan at 120 minutes instead of its own limit")
    cur_cost = sum(g["payout_due_inr"] for g in elig)
    scen = 0.0
    for g in gold:
        if g["cancelled"] is None:  # no flight record
            continue
        if g["status"] == "ACTIVE" and g["purchase_date"] < g["travel_date"] and (g["cancelled"] or (g["delay"] or 0) >= 120):
            v = version(g["plan_id"], g["purchase_date"])
            scen += v["payout_usd"] * rate_on("USD", g["travel_date"])
    print(f"  current ₹{cur_cost:,.0f}  ->  scenario ₹{scen:,.0f}  (+{(scen - cur_cost) / cur_cost:.0%})")
    results["threshold_scenario_increase_pct"] = round((scen - cur_cost) / cur_cost * 100, 1)

    print("\n=== 6. Payout turnaround (days from flight to first payment)")
    t = [g["turnaround_days"] for g in gold if g["turnaround_days"] is not None]
    print(f"  average {statistics.mean(t):.1f}  median {statistics.median(t):.0f}  within 7 days {sum(x <= 7 for x in t) / len(t):.0%}")

    print("\n=== 7. Multi-currency totals in INR")
    for cur in ("USD", "EUR", "INR"):
        prem = sum(g["premium_inr"] for g in gold if g["currency"] == cur and g["premium_inr"] is not None)
        paid = sum(x["amount"] * rate_on(x["currency"], silver[pid]["travel_date"])
                   for pid, xs in pays_by_policy.items() for x in xs if x["currency"] == cur)
        print(f"  {cur}: premiums ₹{prem:,.0f}  payouts ₹{paid:,.0f}")

    print("\n=== 8. Data quality scorecard")
    ids = [r["policy_id"] for r in pol_raw]
    dq = {"raw_rows": len(pol_raw), "unique_policies": len(set(ids)), "duplicate_rows": len(ids) - len(set(ids)),
          "null_premium": sum(blank(r["premium"]) for r in pol_raw), "null_currency": sum(blank(r["currency"]) for r in pol_raw),
          "null_status": sum(blank(r["status"]) for r in pol_raw), "null_customer_id": sum(blank(r["customer_id"]) for r in pol_raw),
          "bought_after_flight": sum(1 for g in gold if g["purchase_date"] > g["travel_date"]),
          "unparsed_dates": sum(1 for r in pol_raw if parse_date(r["purchase_date"]) is None or parse_date(r["travel_date"]) is None),
          "date_formats_seen": len({("iso" if "-" in r["purchase_date"][:5] and r["purchase_date"][4] == "-" else
                                     "dmy" if "-" in r["purchase_date"] else "mdy") for r in pol_raw})}
    for k, v in dq.items():
        print(f"  {k:<20} {v:>6,}")
    results["dq"] = dq
    save("data_quality_scorecard", [{"metric": k, "value": v} for k, v in dq.items()])

    print("\n=== 9. Plan history (SCD Type 2)")
    for h in history:
        n = sum(1 for g in gold if g["plan_id"] == h["plan_id"] and h["valid_from"] <= g["purchase_date"] <= h["valid_to"])
        print(f"  {h['plan_id']} {h['plan_name']:<9} {h['threshold']:>3} min  {h['valid_from']} -> {h['valid_to']}  "
              f"current={h['is_current']}  policies={n:,}")
    results["plan_versions"] = len(history)
    save("plan_history", [{**h, "valid_from": h["valid_from"].isoformat(), "valid_to": h["valid_to"].isoformat()} for h in history])

    print("\n=== 10. Last-minute buying (payout rate by days bought before the flight)")
    lm_rows = []
    for label, lo, hi in (("0-3 days", 0, 3), ("4-14 days", 4, 14), ("15+ days", 15, 999)):
        g_ = [g for g in gold if lo <= g["lead_days"] <= hi and g["status"] == "ACTIVE"]
        rate_ = sum(g["is_eligible"] for g in g_) / len(g_)
        lm_rows.append({"bucket": label, "policies": len(g_), "payout_rate": round(rate_, 3)})
        print(f"  {label:<10} {len(g_):>5,} policies  payout rate {rate_:.1%}")
    save("last_minute_analysis", lm_rows)

    # ------------------------------------------------------------------ compare with the generator
    exp = json.loads((DATA / "expected_results.json").read_text(encoding="utf-8"))
    checks = [
        ("unique policies", dq["unique_policies"], exp["policies"]["unique_policies"]),
        ("duplicate rows", dq["duplicate_rows"], exp["policies"]["duplicate_rows"]),
        ("null premium", dq["null_premium"], exp["nulls_unique_policies"]["premium"]),
        ("null currency", dq["null_currency"], exp["nulls_unique_policies"]["currency"]),
        ("null status", dq["null_status"], exp["nulls_unique_policies"]["status"]),
        ("null customer_id", dq["null_customer_id"], exp["nulls_unique_policies"]["customer_id"]),
        ("bought after flight", dq["bought_after_flight"], exp["bought_after_flight"]),
        ("unparsed dates", dq["unparsed_dates"], 0),
        ("eligible policies", results["eligible_policies"], exp["eligible_policies"]),
        ("eligible PL01", results["eligible_by_plan"]["PL01"], exp["eligible_by_plan"]["PL01"]),
        ("eligible PL02", results["eligible_by_plan"]["PL02"], exp["eligible_by_plan"]["PL02"]),
        ("eligible PL03", results["eligible_by_plan"]["PL03"], exp["eligible_by_plan"]["PL03"]),
        ("eligible not paid", recon["ELIGIBLE_NOT_PAID"], exp["reconciliation"]["eligible_not_paid"]),
        ("paid not eligible", recon["PAID_NOT_ELIGIBLE"], exp["reconciliation"]["paid_not_eligible"]),
        ("paid twice", recon["PAID_TWICE"], exp["reconciliation"]["paid_twice"]),
        ("plan versions (SCD2)", len(history), exp["scd2"]["plan_versions"]),
    ]
    print("\n=== Checks against expected_results.json")
    bad = 0
    for name, got, want in checks:
        ok = got == want
        bad += not ok
        print(f"  [{'PASS' if ok else 'FAIL'}] {name:<22} got {got:>6}  expected {want:>6}")
    print(f"\n{len(checks) - bad}/{len(checks)} checks passed. Expected Gold outputs written to {OUT.name}/")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
