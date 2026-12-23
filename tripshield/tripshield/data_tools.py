"""Structured lookups: historical flights, airlines, plan versions and the Gold payout table.

Locally these read CSV files in data/. On Databricks, point them at the Silver/Gold
Delta tables instead (see databricks/tripshield_rag_databricks.py).
"""
import csv
import re
from collections import defaultdict
from datetime import date, timedelta
from typing import Dict, List, Optional

from . import config

CANCEL_REASON = {"A": "airline", "B": "weather", "C": "national air system", "D": "security"}
HIST_NOTE = "Note: this comes from historical flight records for January 2015, not live flight status."


def _nice(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.day} {d:%B %Y}"


def _hm(minutes: int) -> str:
    h, m = divmod(int(minutes), 60)
    return f"{h}-hour" if not m else f"{h} h {m} min" if h else f"{m}-minute"


def _read(path) -> List[Dict[str, str]]:
    try:
        with open(path, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))
    except FileNotFoundError:
        return []


class DataTools:
    def __init__(self):
        self.airlines = {r["IATA_CODE"]: r["AIRLINE"] for r in _read(config.AIRLINES_CSV)}
        self.flights = _read(config.FLIGHTS_CSV)
        self.plans = _read(config.PLANS_CSV)
        self.gold = {r["policy_id"].upper(): r for r in _read(config.GOLD_CSV)}
        # look up by number so POL00002 and POL000002 (data project format) both work
        self.gold_by_num = {int(re.sub(r"\D", "", k)): r for k, r in self.gold.items() if re.search(r"\d", k)}
        self.rates = {(r["rate_date"], r["currency"]): float(r["rate_to_inr"]) for r in _read(config.RATES_CSV)}
        self.rate_dates = sorted({k[0] for k in self.rates})

    # ---------- currency ----------
    def rate_date_for(self, on: Optional[date] = None) -> Optional[str]:
        """Closest rate date on or before `on` (latest available if `on` is None or out of range)."""
        if not self.rate_dates:
            return None
        if on is None:
            return self.rate_dates[-1]
        iso = on.isoformat()
        earlier = [x for x in self.rate_dates if x <= iso]
        return earlier[-1] if earlier else self.rate_dates[0]

    def convert(self, amount: float, src: str, dst: str, on: Optional[date] = None):
        """Return (converted_amount, rate_date) or (None, None) if no rate is available."""
        rd = self.rate_date_for(on)
        a, b = self.rates.get((rd, src.upper())), self.rates.get((rd, dst.upper()))
        if rd is None or a is None or b is None:
            return None, None
        return amount * a / b, rd

    def inr(self, usd: float, on: Optional[date] = None) -> str:
        """' (about ₹2,476)' or '' if no rates are loaded."""
        v, _ = self.convert(usd, "USD", "INR", on)
        return f" (about ₹{v:,.0f})" if v is not None else ""

    def rate_note(self, on: Optional[date] = None) -> str:
        rd = self.rate_date_for(on)
        if not rd:
            return ""
        return f"Rupee amounts use the {_nice(rd)} rate of ₹{self.rates[(rd, 'USD')]:.2f} per US dollar."

    # ---------- airlines ----------
    def airline_name(self, code: str) -> Optional[str]:
        name = self.airlines.get(code.upper())
        return re.sub(r"\s+(Inc|Co)\.$", "", name) if name else None

    def find_airline_by_name(self, text: str) -> Optional[str]:
        t = text.lower()
        for code, name in self.airlines.items():
            first = name.lower().split()[0]
            if first not in ("american", "us") and first in t:
                return code
        if "american eagle" in t:
            return "MQ"
        if "american" in t:
            return "AA"
        if "us airways" in t:
            return "US"
        return None

    # ---------- flights ----------
    def find_flights(self, code: str, number: str, day: Optional[int] = None) -> List[Dict[str, str]]:
        out = [f for f in self.flights if f["AIRLINE"] == code.upper() and f["FLIGHT_NUMBER"] == str(int(number))]
        if day:
            out = [f for f in out if int(f["DAY"]) == day]
        return out

    def describe_flight(self, f: Dict[str, str]) -> str:
        d = date(int(f["YEAR"]), int(f["MONTH"]), int(f["DAY"]))
        sched = f["SCHEDULED_DEPARTURE"].zfill(4)
        name = self.airline_name(f["AIRLINE"]) or f["AIRLINE"]
        line = (f"{name} flight {f['AIRLINE']} {f['FLIGHT_NUMBER']}, {f['ORIGIN_AIRPORT']} to "
                f"{f['DESTINATION_AIRPORT']} on {d.day} {d:%B %Y}, scheduled to depart at {sched[:2]}:{sched[2:]}. ")
        if f["CANCELLED"] == "1":
            reason = CANCEL_REASON.get(f.get("CANCELLATION_REASON", ""), "not recorded")
            line += f"The flight record shows it was cancelled (reason: {reason}, code {f.get('CANCELLATION_REASON') or '-'})."
        else:
            delay = int(float(f["DEPARTURE_DELAY"] or 0))
            line += ("It departed on time or early." if delay <= 0 else
                     f"It departed {delay} minutes late ({_hm(delay) if delay % 60 == 0 else f'{delay // 60} h {delay % 60} min'}).")
        return line

    # ---------- plans ----------
    def plan_versions(self):
        return self.plans

    @staticmethod
    def period_label(p) -> str:
        """'' for a plan that never changed, otherwise e.g. ' (bought before 10 Jan 2015)'."""
        if p["valid_from"] <= "2014-12-01" and p["valid_to"].startswith("9999"):
            return ""
        if p["valid_to"].startswith("9999"):
            return f" (bought from {_nice(p['valid_from'])})"
        nxt = date.fromisoformat(p["valid_to"]) + timedelta(days=1)
        return f" (bought before {_nice(nxt.isoformat())})"

    def version_for(self, plan_name: str, purchase: Optional[date]):
        """Plan version(s) that apply: one if the purchase date is known, else all versions."""
        rows = [p for p in self.plans if p["plan_name"] == plan_name.upper()]
        if purchase:
            rows = [p for p in rows if p["valid_from"] <= purchase.isoformat() <= p["valid_to"]] or rows
        return rows

    def thresholds_for_delay(self, minutes: int, plans=None, on: Optional[date] = None) -> List[str]:
        lines = []
        for p in plans or self.plans:
            thr = int(p["threshold_minutes"])
            usd = int(p["payout_amount_usd"])
            verdict = (f"qualifies for the fixed {usd} USD payout{self.inr(usd, on)}" if minutes >= thr
                       else f"does not qualify ({thr - minutes} minutes short)")
            lines.append(f"- {p['plan_name'].title()}{self.period_label(p)}, {_hm(thr)} limit: {verdict}")
        return lines

    # ---------- historical delay insights ----------
    def airline_stats(self) -> List[str]:
        agg = defaultdict(lambda: [0, 0, 0])  # flights, delayed>=120, cancelled
        for f in self.flights:
            a = agg[f["AIRLINE"]]
            a[0] += 1
            if f["CANCELLED"] == "1":
                a[2] += 1
            elif f["DEPARTURE_DELAY"] and float(f["DEPARTURE_DELAY"]) >= 120:
                a[1] += 1
        rows = sorted(agg.items(), key=lambda kv: -(kv[1][1] + kv[1][2]) / kv[1][0])
        return [f"- {self.airline_name(c) or c} ({c}): {(d + x) / n:.0%} of {n} flights disrupted "
                f"({d} delayed 2 hours or more, {x} cancelled)" for c, (n, d, x) in rows[:5]]

    def route_stats(self) -> List[str]:
        agg = defaultdict(lambda: [0, 0])
        for f in self.flights:
            k = f"{f['ORIGIN_AIRPORT']}-{f['DESTINATION_AIRPORT']}"
            agg[k][0] += 1
            if f["CANCELLED"] == "1" or (f["DEPARTURE_DELAY"] and float(f["DEPARTURE_DELAY"]) >= 120):
                agg[k][1] += 1
        rows = sorted(agg.items(), key=lambda kv: (-kv[1][1], -kv[1][0]))
        return [f"- {k.replace('-', ' to ')}: {d} of {n} flights delayed 2 hours or more, or cancelled"
                for k, (n, d) in rows[:5]]

    # ---------- Gold payout table ----------
    def policy(self, policy_id: str) -> Optional[Dict[str, str]]:
        row = self.gold.get(policy_id.upper())
        if row is None and re.search(r"\d", policy_id):
            row = self.gold_by_num.get(int(re.sub(r"\D", "", policy_id)))
        return row
