"""Structured lookups: historical flights, airlines, plan versions and the Gold payout table.

Locally these read CSV files in data/. On Databricks, point them at the Silver/Gold
Delta tables instead (see databricks/tripshield_rag_databricks.py).
"""
import csv
import json
import re
import time
import urllib.request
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
    # Live rates: today's official reference rates, refreshed at most once an hour.
    # Order: European Central Bank (Frankfurter) -> ExchangeRate-API -> the stored daily table.
    _live_checked = 0.0
    live_source = None

    def _refresh_live(self):
        if not config.LIVE_RATES or time.time() - self._live_checked < 3600:
            return
        self._live_checked = time.time()
        sources = [
            ("European Central Bank", "https://api.frankfurter.dev/v1/latest?base=USD&symbols=INR,EUR",
             lambda j: (j["date"], j["rates"]["INR"], j["rates"]["EUR"])),
            ("ExchangeRate-API", "https://open.er-api.com/v6/latest/USD",
             lambda j: (time.strftime("%Y-%m-%d", time.gmtime(j["time_last_update_unix"])),
                        j["rates"]["INR"], j["rates"]["EUR"])),
        ]
        for name, url, parse in sources:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "tripshield"})
                with urllib.request.urlopen(req, timeout=6) as r:
                    day, inr_per_usd, eur_per_usd = parse(json.load(r))
                self.rates.update({(day, "USD"): float(inr_per_usd), (day, "EUR"): float(inr_per_usd) / float(eur_per_usd),
                                   (day, "INR"): 1.0})
                if day not in self.rate_dates:
                    self.rate_dates = sorted(self.rate_dates + [day])
                self.live_date, self.live_source = day, name
                return
            except Exception:
                continue  # offline or service down: try the next one, then fall back to the table

    def rate_date_for(self, on: Optional[date] = None) -> Optional[str]:
        """Closest rate date on or before `on`; with no date, today's live rate (or the latest stored one)."""
        if on is None:
            self._refresh_live()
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
        if self.live_source and rd == getattr(self, "live_date", None):
            return (f"Rupee amounts use today's live rate from the {self.live_source} "
                    f"({_nice(rd)}): ₹{self.rates[(rd, 'USD')]:.2f} per US dollar.")
        return f"Rupee amounts use the {_nice(rd)} rate of ₹{self.rates[(rd, 'USD')]:.2f} per US dollar."

    # ---------- live flight status (optional, AviationStack) ----------
    def live_flight(self, code: str, number: str) -> Optional[Dict]:
        """Today's (or the latest) status of a flight, or None when no key is set or nothing is found.
        Needs AVIATIONSTACK_API_KEY. Note: AviationStack's free plan only allows http, not https."""
        key = config.AVIATIONSTACK_API_KEY
        if not key:
            return None
        url = (f"http://api.aviationstack.com/v1/flights?access_key={key}"
               f"&flight_iata={code.upper()}{int(number)}&limit=10")
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "tripshield"}),
                                        timeout=8) as r:
                rows = json.load(r).get("data") or []
        except Exception:
            return None
        if not rows:
            return None
        f = sorted(rows, key=lambda x: x.get("flight_date") or "", reverse=True)[0]
        dep, arr = f.get("departure") or {}, f.get("arrival") or {}
        return {"date": f.get("flight_date"), "status": (f.get("flight_status") or "unknown").lower(),
                "airline": (f.get("airline") or {}).get("name") or self.airline_name(code) or code,
                "origin": dep.get("iata"), "destination": arr.get("iata"),
                "scheduled": dep.get("scheduled"), "actual": dep.get("actual") or dep.get("estimated"),
                "delay": dep.get("delay")}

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
            line += (f"It departed on time (recorded delay {delay} minutes)." if delay == 0 else
                     f"It departed {-delay} minutes early (recorded delay {delay} minutes)." if delay < 0 else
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

    def thresholds_for_delay(self, minutes: int, plans=None, on: Optional[date] = None,
                             show_period: bool = True) -> List[str]:
        lines = []
        for p in plans or self.plans:
            thr = int(p["threshold_minutes"])
            usd = int(p["payout_amount_usd"])
            verdict = (f"qualifies for the fixed {usd} USD payout{self.inr(usd, on)}" if minutes >= thr
                       else f"does not qualify ({thr - minutes} minutes short)")
            period = self.period_label(p) if show_period else ""
            lines.append(f"- {p['plan_name'].title()}{period}, threshold {thr} minutes ({thr // 60} hours): {verdict}")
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

    def airport_stats(self) -> List[str]:
        agg = defaultdict(lambda: [0, 0])
        for f in self.flights:
            a = agg[f["ORIGIN_AIRPORT"]]
            a[0] += 1
            if f["CANCELLED"] == "1" or (f["DEPARTURE_DELAY"] and float(f["DEPARTURE_DELAY"]) >= 120):
                a[1] += 1
        rows = sorted(agg.items(), key=lambda kv: (-kv[1][1] / kv[1][0], -kv[1][0]))
        return [f"- {k}: {d} of {n} departures delayed 2 hours or more, or cancelled ({d / n:.0%})"
                for k, (n, d) in rows[:5]]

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
