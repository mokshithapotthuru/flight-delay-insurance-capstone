"""TripShield web app. Standard library only.

Run:   python app.py            then open http://localhost:8000
       python app.py --port 8080
On Azure, the same file runs on Azure App Service (startup command: python app.py --host 0.0.0.0 --port 8000).

API (all JSON):
  GET  /api/info                     plans on sale, example questions, mode, today's date, live-rate note
  POST /api/ask      {question, history}                 the assistant
  POST /api/check    {plan, delay_minutes, purchase_date, flight_date, cancelled, status}   exact delay check
  GET  /api/plans                    every plan version (SCD Type 2 history) with payouts in USD/EUR/INR
  GET  /api/policy?id=POL00002       one policy's recorded result, its flight and the plan version used
  GET  /api/flights?q=UA&limit=50    search the historical flights (airline, number, route, airport, day)
  GET  /api/insights?by=airline      disruption by airline | airport | route
  GET  /api/rates                    today's rates (live if available) and the stored daily history
  GET  /api/docs                     the 29 policy sections
"""
import argparse
import json
import os
import re
from collections import defaultdict
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from tripshield import TripShield, config

ROOT = Path(__file__).resolve().parent
BOT = TripShield()
EXAMPLES = [{"group": c.get("group", "Questions"), "question": c["question"]}
            for c in json.loads((ROOT / "tests" / "test_questions.json").read_text(encoding="utf-8"))
            if not c.get("history")]          # follow-up tests need a previous question, so not listed
PLAN_IDS = {"basic": "PL01", "standard": "PL02", "premium": "PL03"}


def money(usd: float, on=None):
    d = BOT.data
    inr, rd = d.convert(usd, "USD", "INR", on)
    eur, _ = d.convert(usd, "USD", "EUR", on)
    return {"usd": round(usd, 2), "inr": round(inr or 0, 2), "eur": round(eur or 0, 2), "rate_date": rd}


def info():
    """Plan cards = the plans on sale today, with rupee amounts at today's live rate."""
    plans = [{"name": p["plan_name"].title(), "threshold": int(p["threshold_minutes"]),
              "payout": int(p["payout_amount_usd"]),
              "inr": round(BOT.data.convert(float(p["payout_amount_usd"]), "USD", "INR")[0] or 0)}
             for p in BOT.data.plan_versions() if p["is_current"] == "True"]
    return {"mode": BOT.mode, "examples": EXAMPLES, "plans": plans, "sections": len(BOT.chunks),
            "today": date.today().strftime("%d %B %Y").lstrip("0"), "rate_note": BOT.data.rate_note(),
            "live_rates": BOT.data.live_source is not None,
            "live_flights": bool(config.AVIATIONSTACK_API_KEY), "ai": BOT.mode.startswith("Local AI")}


def plans():
    out = []
    for p in BOT.data.plan_versions():
        usd = float(p["payout_amount_usd"])
        out.append({"plan_id": p["plan_id"], "name": p["plan_name"].title(), "threshold": int(p["threshold_minutes"]),
                    "valid_from": p["valid_from"], "valid_to": p["valid_to"], "current": p["is_current"] == "True",
                    "payout": money(usd)})
    return {"versions": out, "rate_note": BOT.data.rate_note()}


def check(body):
    """Exact payout check: the same rules as the payout platform (plan version on the purchase date)."""
    plan = str(body.get("plan", "")).lower()
    if plan not in PLAN_IDS:
        return {"error": "plan must be basic, standard or premium"}
    try:
        delay = int(float(body.get("delay_minutes", 0)))
    except (TypeError, ValueError):
        return {"error": "delay_minutes must be a number"}
    purchase = body.get("purchase_date") or None
    flight = body.get("flight_date") or None
    cancelled = bool(body.get("cancelled"))
    status = str(body.get("status", "ACTIVE")).upper()
    pdate = date.fromisoformat(purchase) if purchase else None
    fdate = date.fromisoformat(flight) if flight else None
    versions = BOT.data.version_for(plan, pdate)
    v = versions[-1]                                   # no purchase date: the plan as sold today
    thr, usd = int(v["threshold_minutes"]), float(v["payout_amount_usd"])
    steps = [
        {"label": "Policy is active", "ok": status == "ACTIVE", "detail": f"status {status}"},
        {"label": "Bought before the flight date", "ok": not (pdate and fdate) or pdate < fdate,
         "detail": "not checked (dates not given)" if not (pdate and fdate) else f"{purchase} vs {flight}"},
        {"label": "Flight cancelled or delay at or above threshold", "ok": cancelled or delay >= thr,
         "detail": "flight cancelled" if cancelled else f"{delay} min vs {thr} min threshold"},
    ]
    eligible = all(s["ok"] for s in steps)
    return {"plan": v["plan_name"].title(), "plan_id": v["plan_id"], "threshold": thr,
            "version_from": v["valid_from"], "version_to": v["valid_to"], "rule_change_applied": len(versions) == 1
            and plan == "standard" and bool(pdate), "delay_minutes": delay, "cancelled": cancelled,
            "eligible": eligible, "short_by": 0 if eligible or cancelled else max(thr - delay, 0),
            "steps": steps, "payout": money(usd if eligible else 0.0, fdate),
            "full_payout": money(usd, fdate), "rate_note": BOT.data.rate_note(fdate)}


def policy(pid: str):
    p = BOT.data.policy(pid or "")
    if not p:
        return {"error": f"Policy {pid} not found. Try POL00002, POL00004, POL00006, POL00028 or POL00048."}
    code, num, ymd, origin = p["flight_key"].split("_")
    flight = next((f for f in BOT.data.find_flights(code, num, int(ymd[6:])) if f["ORIGIN_AIRPORT"] == origin), None)
    eligible = p["is_eligible"] == "True"
    return {"policy": p, "airline": BOT.data.airline_name(code) or code, "flight_code": f"{code} {num}",
            "origin": origin, "destination": flight["DESTINATION_AIRPORT"] if flight else None,
            "departure_delay": None if p["departure_delay"] == "" else int(p["departure_delay"]),
            "cancelled": p["cancelled"] == "1", "eligible": eligible,
            "payout": money(float(p["payout_due_usd"] or 0), date.fromisoformat(p["travel_date"])),
            "explanation": BOT.ask(f"Why was policy {pid} not paid?" if not eligible else f"status of {pid}")["answer"]}


def flights(q: str, limit: int):
    q = (q or "").strip().upper()
    rows = []
    for f in BOT.data.flights:
        code = f"{f['AIRLINE']} {f['FLIGHT_NUMBER']}"
        route = f"{f['ORIGIN_AIRPORT']}-{f['DESTINATION_AIRPORT']}"
        name = (BOT.data.airline_name(f["AIRLINE"]) or "").upper()
        if q and not any(q in s for s in (code, code.replace(" ", ""), route, name, f["ORIGIN_AIRPORT"],
                                           f["DESTINATION_AIRPORT"], f"JAN {f['DAY']}")):
            continue
        delay = None if f["CANCELLED"] == "1" or f["DEPARTURE_DELAY"] == "" else int(float(f["DEPARTURE_DELAY"]))
        rows.append({"code": code, "airline": BOT.data.airline_name(f["AIRLINE"]), "day": int(f["DAY"]),
                     "origin": f["ORIGIN_AIRPORT"], "destination": f["DESTINATION_AIRPORT"],
                     "scheduled": f["SCHEDULED_DEPARTURE"].zfill(4), "delay": delay,
                     "cancelled": f["CANCELLED"] == "1", "reason": f.get("CANCELLATION_REASON", "")})
    return {"total": len(rows), "flights": rows[:limit]}


def insights(by: str):
    key = {"airline": lambda f: f["AIRLINE"], "airport": lambda f: f["ORIGIN_AIRPORT"],
           "route": lambda f: f"{f['ORIGIN_AIRPORT']}-{f['DESTINATION_AIRPORT']}"}.get(by)
    if not key:
        return {"error": "by must be airline, airport or route"}
    agg = defaultdict(lambda: {"flights": 0, "cancelled": 0, "delayed_2h": 0, "delay_sum": 0, "delay_n": 0})
    for f in BOT.data.flights:
        a = agg[key(f)]
        a["flights"] += 1
        if f["CANCELLED"] == "1":
            a["cancelled"] += 1
        elif f["DEPARTURE_DELAY"]:
            d = float(f["DEPARTURE_DELAY"])
            a["delayed_2h"] += d >= 120
            a["delay_sum"] += d
            a["delay_n"] += 1
    rows = []
    for k, a in agg.items():
        if by == "route" and a["flights"] < 3:
            continue                                   # too few flights to rank fairly
        rows.append({"key": k, "label": BOT.data.airline_name(k) if by == "airline" else k, "flights": a["flights"],
                     "cancelled": a["cancelled"], "delayed_2h": a["delayed_2h"],
                     "avg_delay": round(a["delay_sum"] / a["delay_n"], 1) if a["delay_n"] else None,
                     "disruption": round((a["cancelled"] + a["delayed_2h"]) / a["flights"], 4)})
    rows.sort(key=lambda r: (-r["disruption"], -r["flights"]))
    return {"by": by, "rows": rows[:12], "note": "Historical January 2015 flight records, not current performance."}


def rates():
    d = BOT.data
    d.rate_date_for(None)                              # refreshes the live rate (hourly)
    today = d.rate_date_for(None)
    hist = sorted({k[0] for k in d.rates if k[0] <= "2015-01-31"})
    return {"today": {"date": today, "source": d.live_source or "stored table", "usd": d.rates[(today, "USD")],
                      "eur": d.rates[(today, "EUR")]},
            "history": [{"date": x, "usd": d.rates[(x, "USD")], "eur": d.rates[(x, "EUR")]} for x in hist]}


def docs():
    return {"sections": [{"id": c.section.split()[0], "title": c.section.split(" ", 1)[1], "doc": c.doc_title,
                          "text": c.text} for c in BOT.chunks]}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json"):
        data = (body if isinstance(body, str) else json.dumps(body)).encode()
        self.send_response(code)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlparse(self.path)
        qs = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            if url.path in ("/", "/index.html"):
                # read on each request, so edits to the page show without a restart
                return self._send(200, (ROOT / "web" / "index.html").read_text(encoding="utf-8"), "text/html")
            routes = {"/api/info": info, "/api/plans": plans, "/api/rates": rates, "/api/docs": docs,
                      "/api/policy": lambda: policy(qs.get("id", "")),
                      "/api/flights": lambda: flights(qs.get("q", ""), min(int(qs.get("limit", 50)), 300)),
                      "/api/insights": lambda: insights(qs.get("by", "airline"))}
            if url.path in routes:
                res = routes[url.path]()
                return self._send(400 if isinstance(res, dict) and "error" in res and url.path != "/api/policy"
                                  else 200, res)
            self._send(404, {"error": "not found"})
        except Exception as e:  # keep the demo alive on bad input
            self._send(500, {"error": str(e)})

    def do_POST(self):
        try:
            n = min(int(self.headers.get("Content-Length", 0)), 10_000)
            body = json.loads(self.rfile.read(n) or b"{}")
            if self.path == "/api/ask":
                question = str(body.get("question", ""))[:1000]
                history = [str(h)[:1000] for h in body.get("history", [])[-5:] if isinstance(h, str)]
                return self._send(200, BOT.ask(question, history))
            if self.path == "/api/check":
                res = check(body)
                return self._send(400 if "error" in res else 200, res)
            self._send(404, {"error": "not found"})
        except Exception as e:
            self._send(500, {"error": str(e)})

    def log_message(self, fmt, *args):
        if not re.search(r'" (200|304) ', fmt % args):    # keep the console quiet for normal requests
            print("%s - %s" % (self.address_string(), fmt % args))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=int(os.getenv("PORT", 8000)))
    a = ap.parse_args()
    print(f"TripShield running on http://{a.host}:{a.port}  (mode: {BOT.mode})")
    ThreadingHTTPServer((a.host, a.port), Handler).serve_forever()
