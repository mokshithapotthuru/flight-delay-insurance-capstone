"""TripShield: routes a question to the right capability and returns an answer with sources.

Routes (checked in this order):
  policy_lookup   "Why didn't policy POL00006 receive a payout?"   -> Gold payout table + rules
  flight_lookup   "Was flight UA 1962 on 3 January late enough?"   -> historical flight record + plan limits
  live_status     "Will my flight tomorrow be delayed?"            -> decline: no live data
  delay_insights  "Which airlines had the most disruption?"        -> aggregate of historical flights
  airline_lookup  "Which airline does code OO belong to?"          -> airline reference file
  delay_check     "STANDARD, bought 5 Jan, 2.5 hours late?"        -> plan version in force + coverage doc
  plan_compare    "Difference between STANDARD and PREMIUM?"       -> plan versions + FAQ
  policy_qa       everything else                                  -> RAG over the policy documents
"""
import re
from datetime import date
from typing import Dict, List, Optional

from . import config
from .data_tools import HIST_NOTE, DataTools, _hm, _nice
from .knowledge import load_chunks
from .llm import NOT_FOUND, generate
from .retriever import build_retriever, tokenize

PLAN_NAMES = {"PL01": "BASIC", "PL02": "STANDARD", "PL03": "PREMIUM"}
WORD_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
            "nine": 9, "ten": 10, "half an": 0.5, "an": 1, "a": 1}

FLIGHT_RE = re.compile(r"\b([A-Z][A-Z0-9]|[0-9][A-Z])\s?-?\s?(\d{1,4})\b")
POLICY_RE = re.compile(r"\bPOL\s?-?(\d{1,6})\b", re.I)
MONTHS = r"(jan(?:uary)?|dec(?:ember)?)"
DATE_RE = re.compile(rf"\b(?:{MONTHS}\s+(\d{{1,2}})|(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{MONTHS})\b"
                     r"|\b(201[45])-(\d{2})-(\d{2})\b", re.I)
HOUR_WORD = r"(?:hours?|hrs?|hr|h|hous|hors|hrus|houres)"
MIN_WORD = r"(?:min\w*|mni\w*|mns?|m)"          # minutes, mins, mintues, minuts, mns
HOURS_RE = re.compile(r"(\d+(?:\.\d+)?|one|two|three|four|five|six|seven|eight|nine|ten|half an|an|a)\s*"
                      rf"{HOUR_WORD}\b(?:\s*(?:and\s*)?(\d+)\s*{MIN_WORD}\b)?", re.I)
MINS_RE = re.compile(rf"(\d+)\s*{MIN_WORD}\b", re.I)
LIVE_RE = re.compile(r"\b(live|right now|currently|real[- ]time|today|tomorrow|tonight|next (?:week|month)|"
                     r"predict|forecast|will (?:my|the|this) flight (?:be |get )?(?:delayed|late|cancell?ed|on time))\b",
                     re.I)
CUR_WORDS = {"usd": "USD", "us dollar": "USD", "us dollars": "USD", "dollar": "USD", "dollars": "USD",
             "eur": "EUR", "euro": "EUR", "euros": "EUR", "inr": "INR", "rupee": "INR", "rupees": "INR",
             "indian rupees": "INR", "indian rupee": "INR"}
CUR_RE = r"\b(indian rupees?|us dollars?|usd|dollars?|eur|euros?|inr|rupees?)\b"
CUR_WORDS.update({"₹": "INR", "$": "USD", "€": "EUR", "rs": "INR", "rs.": "INR"})
AMOUNT_RE = re.compile(r"(₹|\$|€|\busd|\beur|\binr|\brs\.?)\s*(\d[\d,]*(?:\.\d+)?)"
                       r"|(\d[\d,]*(?:\.\d+)?)\s*(indian rupees?|us dollars?|usd|dollars?|eur|euros?|inr|rupees?)\b")
# Details a follow-up may add to the previous question without changing its topic
FOLLOW_UP_DETAIL_WORDS = {"basic", "standard", "premium", "plan", "january", "jan", "december", "dec", "bought",
                          "purchase", "hour", "minute", "if", "get", "payout", "cover", "delay"}
# Words that carry no specific topic: a question made only of these is a general coverage question.
OVERVIEW_WORDS = {"cover", "policy", "flight", "delay", "payout", "insurance", "plan", "work", "tripshield",
                  "eligible", "claim", "travel", "happen", "need", "know", "much", "trip", "want"}
CONDITIONS = ("This applies as long as the policy is active and was bought before the flight date. "
              "The final result is set automatically from the official flight record.")


def parse_date(text: str) -> Optional[date]:
    m = DATE_RE.search(text)
    if not m:
        return None
    mon1, d1, d2, mon2, y, mo, dd = m.groups()
    if y:
        return date(int(y), int(mo), int(dd))
    mon, day = (mon1, d1) if mon1 else (mon2, d2)
    month = 1 if mon.lower().startswith("jan") else 12
    return date(2015 if month == 1 else 2014, month, int(day))


def parse_delay_minutes(text: str) -> Optional[int]:
    m = HOURS_RE.search(text)
    if m:
        n = m.group(1).lower()
        hours = float(WORD_NUM.get(n, n)) if n in WORD_NUM else float(n)
        return int(hours * 60) + int(m.group(2) or 0)
    m = MINS_RE.search(text)
    return int(m.group(1)) if m else None


class TripShield:
    def __init__(self):
        self.chunks = load_chunks()
        self.retriever = build_retriever(self.chunks)
        self.data = DataTools()
        self.by_id = {c.chunk_id: c for c in self.chunks}

    # ------------------------------------------------------------------ public
    def ask(self, question: str, history: Optional[List[str]] = None) -> Dict:
        """history = the customer's earlier questions in this chat, oldest first."""
        q = question.strip()
        if history and self._is_follow_up(q):
            # "will I get it?", "what about Premium?" -> read together with the last full question
            base = next((h for h in reversed(history) if h.strip() and not self._is_follow_up(h)), None)
            # a new topic ("what about hotels?") is answered on its own first
            new_topic = [t for t in tokenize(q) if t not in FOLLOW_UP_DETAIL_WORDS and not t.isdigit()]
            if new_topic:
                alone = self.ask(q)
                if not alone["declined"]:
                    return alone
            if base:
                res = self.ask(f"{q} {base.strip()}")   # new details first, so they win
                res["follow_up_of"] = base
                return res
        if not q:
            return self._out("empty", "Please type a question about your flight delay cover.", [])
        if re.fullmatch(r"(hi|hello|hey|help|good (morning|afternoon|evening))[!. ]*", q, re.I):
            return self._out("greeting", "Hello, and welcome to TripShield. I can explain your cover, check a "
                             "delay against your plan, look up a January 2015 flight, or explain a payout result "
                             "if you give me your policy number.", [])
        for route in (self._policy_lookup, self._flight_lookup, self._live_status, self._delay_insights,
                      self._airline_lookup, self._currency, self._delay_check, self._plan_compare,
                      self._exclusions_overview, self._coverage_overview):
            res = route(q)
            if res:
                return res
        return self._policy_qa(q)

    @property
    def mode(self) -> str:
        return "Azure OpenAI (generative RAG)" if config.llm_enabled() else "Local (extractive RAG)"

    # ------------------------------------------------------------------ helpers
    def _out(self, intent: str, answer: str, sources: List[str], declined: bool = False) -> Dict:
        return {"intent": intent, "answer": answer, "sources": sources, "declined": declined}

    def _cite(self, *chunk_ids: str) -> List[str]:
        return [self.by_id[c].citation for c in chunk_ids if c in self.by_id]

    def _amount_text(self, usd: float, currency: str, on: Optional[date]) -> str:
        """'60 USD, paid as €48.70 (about ₹3,712)' using the rate for the flight date."""
        cur = (currency or "USD").upper()
        inr, rd = self.data.convert(usd, "USD", "INR", on)
        if inr is None:
            return f"{usd:.0f} USD"
        if cur == "INR":
            return f"{usd:.0f} USD, paid as ₹{inr:,.2f} at the {_nice(rd)} rate"
        if cur == "EUR":
            eur, _ = self.data.convert(usd, "USD", "EUR", on)
            return f"{usd:.0f} USD, paid as €{eur:,.2f} (about ₹{inr:,.0f}) at the {_nice(rd)} rate"
        return f"{usd:.0f} USD (about ₹{inr:,.0f} at the {_nice(rd)} rate)"

    @staticmethod
    def _content_words(q: str) -> List[str]:
        return [t for t in tokenize(q) if t not in OVERVIEW_WORDS]

    def _is_follow_up(self, q: str) -> bool:
        """Short questions that only make sense with the previous one."""
        ql = q.lower().strip(" ?!.")
        if POLICY_RE.search(q) or FLIGHT_RE.search(q) or parse_delay_minutes(q) is not None:
            return False
        if re.match(r"^(what|how) about\b|^and\b|^(so|then)\b|^same\b", ql):
            return True
        pronoun = re.search(r"\b(it|that|this|them|those|same)\b", ql)
        return bool(pronoun) and len(tokenize(q)) <= 2

    @staticmethod
    def _plan_in(q: str) -> Optional[str]:
        m = re.search(r"\b(basic|standard|premium)\b", q, re.I)
        return m.group(1).upper() if m else None

    # ------------------------------------------------------------------ routes
    def _policy_lookup(self, q):
        m = POLICY_RE.search(q)
        if not m:
            return None
        pid = f"POL{int(m.group(1)):05d}"
        p = self.data.policy(pid)
        if p:
            pid = p["policy_id"]
        if not p:
            return self._out("policy_lookup", f"I couldn't find policy {pid} in our payout records. Please check "
                             "the number on your confirmation email, or contact customer support.",
                             ["Payout records"], declined=True)
        plan = PLAN_NAMES.get(p["plan_id"], p["plan_id"]).title()
        code, num, _, origin = p["flight_key"].split("_")
        eligible = p["is_eligible"] == "True"
        reason = p["reason"]
        if reason.startswith("Departure delay"):
            mins = re.findall(r"\d+", reason)
            reason = (f"the flight departed {mins[0]} minutes late, which "
                      f"{'meets' if eligible else 'is below'} the {mins[1]}-minute limit of your plan")
        elif reason == "Flight was cancelled":
            reason = "the flight was cancelled, which is covered under every plan"
        elif "after the flight" in reason:
            reason = "the policy was bought on or after the flight date, and cover must be bought before the flight"
        elif "CANCELLED" in reason:
            reason = "the policy had been cancelled, so it was no longer active on the flight date"
        lines = [f"Policy {pid} is a {plan} policy bought on {_nice(p['purchase_date'])} for "
                 f"{self.data.airline_name(code) or code} flight {code} {num} from {origin} on {_nice(p['travel_date'])}.",
                 f"\n{'It qualifies for a payout' if eligible else 'It does not qualify for a payout'} because {reason}."]
        if p["plan_id"] == "PL02" and p["threshold_applied"] == "180" and not eligible and p["departure_delay"] \
                and int(p["departure_delay"]) >= 120:
            lines.append(" Your policy was bought before the Standard plan changed to a 2-hour limit on "
                         "10 January 2015, so the 3-hour limit in force on your purchase date applies.")
        if eligible:
            amount = self._amount_text(float(p["payout_due_usd"]), p["currency"],
                                       date.fromisoformat(p["travel_date"]))
            if p["recon_status"] == "PAID":
                lines.append(f"\nThe payout of {amount} was sent on {_nice(p['paid_date'])}.")
            else:
                lines.append(f"\nA payout of {amount} is due but has not been sent yet. We have flagged it for "
                             "the payments team. If you have not received it within 30 days of the flight, please "
                             "contact customer support.")
        return self._out("policy_lookup", "".join(lines),
                         ["Payout records"] + self._cite("01_coverage_and_eligibility#1.2", "04_faq#4.1"))

    def _flight_lookup(self, q):
        for m in FLIGHT_RE.finditer(q):
            code, num = m.group(1).upper(), m.group(2)
            if not self.data.airline_name(code):
                # not a 2015 US carrier: only a live lookup can answer (e.g. AI 101, 6E 2134)
                if config.AVIATIONSTACK_API_KEY and parse_date(q) is None:
                    live = self._live_flight_answer(code, num, q)
                    if live:
                        return live
                continue
            d = parse_date(q)
            if d is None:                      # no date given: try today's live status first
                live = self._live_flight_answer(code, num, q)
                if live:
                    return live
            flights = self.data.find_flights(code, num, d.day if d and d.month == 1 else None)
            fdate = date(int(flights[0]["YEAR"]), int(flights[0]["MONTH"]), int(flights[0]["DAY"])) if flights else None
            name = self.data.airline_name(code)
            if not flights:
                when = f" on {d.day} {d:%B %Y}" if d else ""
                return self._out("flight_lookup",
                                 f"I couldn't find {name} flight {code} {num}{when} in our January 2015 flight "
                                 "records. Please check the flight number and date.",
                                 ["Flight records, January 2015"], declined=True)
            parts = [self.data.describe_flight(f) for f in flights[:5]]
            f = flights[0]
            plan = self._plan_in(q)
            if f["CANCELLED"] == "1":
                parts.append("\nA cancelled flight is covered under every plan, so an active policy bought before "
                             "the flight date receives the full payout of its plan.")
                cites = ["01_coverage_and_eligibility#1.5"]
            else:
                delay = max(int(float(f["DEPARTURE_DELAY"] or 0)), 0)
                plans = self.data.version_for(plan, parse_date(q)) if plan else None
                parts.append("\nHow that delay compares with each plan:\n" +
                             "\n".join(self.data.thresholds_for_delay(delay, plans, fdate)))
                parts.append(self.data.rate_note(fdate))
                cites = ["01_coverage_and_eligibility#1.3"]
            parts.append("\n" + HIST_NOTE)
            return self._out("flight_lookup", "\n".join(parts),
                             ["Flight records, January 2015"] + self._cite(*cites))
        return None

    def _live_flight_answer(self, code, num, q):
        f = self.data.live_flight(code, num)
        if not f:
            return None
        hhmm = lambda iso: iso[11:16] if iso and len(iso) >= 16 else "unknown"
        parts = [f"{f['airline']} flight {code} {num}, {f['origin'] or '?'} to {f['destination'] or '?'} on "
                 f"{_nice(f['date']) if f['date'] else 'the latest date'}: status: {f['status']}. "
                 f"Scheduled departure {hhmm(f['scheduled'])}, actual or estimated {hhmm(f['actual'])} (local time)."]
        if f["status"] == "cancelled":
            parts.append("\nA cancelled flight is covered under every plan, if the policy is active and was bought "
                         "before the flight date.")
        elif f["delay"] is not None:
            delay = int(f["delay"])
            plan = self._plan_in(q)
            versions = self.data.version_for(plan, None) if plan else [p for p in self.data.plan_versions()
                                                                        if p["is_current"] == "True"]
            parts.append(f"\nCurrent departure delay: {delay} minutes. Against "
                         f"{'your plan' if plan else 'the current plans'}:\n" +
                         "\n".join(self.data.thresholds_for_delay(delay, versions, show_period=False)))
        parts.append("\nLive data from AviationStack; the final payout uses the official flight record.")
        return self._out("live_flight", "\n".join(parts), ["Live flight status (AviationStack)"] +
                         self._cite("01_coverage_and_eligibility#1.3"))

    def _live_status(self, q):
        if LIVE_RE.search(q) and re.search(r"flight|delay|status|depart|arriv|cancel|weather", q, re.I):
            if config.AVIATIONSTACK_API_KEY:
                return self._out("live_status",
                                 "I can check live status for a specific flight. Please give me the flight number, "
                                 "for example \"Is flight AI 101 delayed today?\". I can't predict future delays.",
                                 self._cite("04_faq#4.6"))
            return self._out("live_status",
                             "I'm not able to give live or future flight status, or predict delays. My flight "
                             "information covers historical records from January 2015 only. For your upcoming "
                             "flight, please check your airline's website or app.",
                             self._cite("04_faq#4.6"), declined=True)
        return None

    def _delay_insights(self, q):
        ql = q.lower()
        if not re.search(r"\b(most|worst|highest|least|best|top|which airlines?|which routes?|hotspots?)\b", ql):
            return None
        if not re.search(r"delay|cancel|late|disrupt|reliab|punctual", ql):
            return None
        if "route" in ql:
            body = "Routes with the most disruption in our records:\n" + "\n".join(self.data.route_stats())
        else:
            body = "Airlines with the highest share of disrupted flights in our records:\n" + \
                   "\n".join(self.data.airline_stats())
        return self._out("delay_insights", f"{body}\n\n{HIST_NOTE} It does not reflect how airlines perform today.",
                         ["Flight records, January 2015"])

    def _airline_lookup(self, q):
        if not re.search(r"airline|carrier|iata|code", q, re.I):
            return None
        m = re.search(r"\b(?:code|is|for)\s+([A-Z][A-Z0-9]|[0-9][A-Z])\b", q)
        if m and self.data.airline_name(m.group(1)):
            c = m.group(1)
            return self._out("airline_lookup", f"{c} is the airline code for {self.data.airline_name(c)}.",
                             ["Airline reference list"])
        c = self.data.find_airline_by_name(q)
        if c and re.search(r"code|iata", q, re.I):
            return self._out("airline_lookup", f"The airline code for {self.data.airline_name(c)} is {c}.",
                             ["Airline reference list"])
        return None

    def _currency(self, q):
        """'How much is 60 USD in rupees?'  /  'USD to INR rate on 15 January?'  /  'Premium payout in INR?'"""
        ql = q.lower()
        plan = self._plan_in(q)
        am = AMOUNT_RE.search(ql)
        wants_rate = re.search(r"exchange rate|conversion rate|\brates?\b", ql)
        wants_conv = re.search(r"convert|how much|worth|equal|in (indian )?rupees|in inr|to inr|into inr|"
                               r"in (us )?dollars|in usd|in euros?|in eur\b", ql)
        if not ((am and wants_conv) or (plan and wants_conv and re.search(CUR_RE, ql)) or
                (wants_rate and (re.search(CUR_RE, ql) or "exchange rate" in ql))):
            return None
        on = parse_date(q)
        rd = self.data.rate_date_for(on)
        if rd is None:
            return None
        src = ["Exchange rates to INR"] + self._cite("03_payout_and_currency#3.4", "03_payout_and_currency#3.5")
        live = self.data.live_source is not None and rd == getattr(self.data, "live_date", None)
        when = _nice(rd)
        rate_phrase = f"today's live rate ({self.data.live_source}, {when})" if live else f"the {when} rate"
        usd_r, eur_r = self.data.rates[(rd, "USD")], self.data.rates[(rd, "EUR")]
        rate_line = f"(1 USD = ₹{usd_r:.2f}, 1 EUR = ₹{eur_r:.2f})"
        if am:
            sym_or_code = am.group(1) or am.group(4)
            amount = float((am.group(2) or am.group(3)).replace(",", ""))
            frm = CUR_WORDS.get(sym_or_code, "USD")
        elif plan and wants_conv:
            v = self.data.version_for(plan, on)[0]
            amount, frm = float(v["payout_amount_usd"]), "USD"
        else:
            heading = (f"Today's live exchange rates ({self.data.live_source}, {when})" if live
                       else f"Exchange rates on {when}")
            body = (f"{heading}:\n- 1 US dollar = ₹{usd_r:.2f}\n- 1 euro = ₹{eur_r:.2f}\n"
                    f"- 1 euro = {eur_r / usd_r:.4f} US dollars\n\nWe use the rate for your flight date to convert "
                    "your payout into your policy currency, and to report all amounts in rupees.")
            if not on:
                body += (" Ask with a date (for example \"the rate on 15 January 2015\") for a past rate; "
                         "stored daily rates cover 1 December 2014 to 31 January 2015.")
            return self._out("currency", body, src)
        rest = ql[am.end():] if am else ql
        targets = [CUR_WORDS[w] for w in re.findall(CUR_RE, rest)] + [CUR_WORDS[w] for w in re.findall(CUR_RE, ql)]
        to = next((c for c in targets if c != frm), "INR" if frm != "INR" else "USD")
        val, _ = self.data.convert(amount, frm, to, on)
        sym = {"INR": "₹", "EUR": "€", "USD": "$"}
        body = f"{sym[frm]}{amount:,.2f} ({frm}) is about {sym[to]}{val:,.2f} ({to}) at {rate_phrase} {rate_line}."
        if plan and not am:
            body = f"The {plan.title()} plan pays a fixed {amount:.0f} USD. " + body
        body += ("\n\nYour actual payout is converted into your policy currency at the rate for your flight date, "
                 "so the exact amount depends on that day's rate.")
        return self._out("currency", body, src)

    def _delay_check(self, q):
        minutes = parse_delay_minutes(q)
        if minutes is None or not re.search(r"delay|late|wait|paid|pay|payout|covered|qualif|eligible|claim", q, re.I):
            return None
        plan = self._plan_in(q)
        bought = None
        m = re.search(r"(?:bought|purchased|took out|got)\b(.{0,50})", q, re.I)
        if m:
            bought = parse_date(m.group(1))
        cites = self._cite("01_coverage_and_eligibility#1.3", "01_coverage_and_eligibility#1.2")
        if plan:
            versions = self.data.version_for(plan, bought)
            if len(versions) == 1:
                v = versions[0]
                thr = int(v["threshold_minutes"])
                ok = minutes >= thr
                when = f" bought on {bought.day} {bought:%B %Y}" if bought else ""
                body = (f"{'Yes' if ok else 'No'}. On a {plan.title()} plan{when}, the delay limit is {thr // 60} hours "
                        f"({thr} minutes). A {minutes}-minute delay "
                        + (f"meets that limit, so it qualifies for the fixed {v['payout_amount_usd']} USD payout"
                           f"{self.data.inr(float(v['payout_amount_usd']))}."
                           if ok else f"is {thr - minutes} minutes short of that limit, so it does not qualify."))
                if plan == "STANDARD" and bought:
                    body += (" The Standard limit changed from 3 hours to 2 hours on 10 January 2015, and the rule "
                             "in force on your purchase date is the one that applies.")
                    cites += self._cite("04_faq#4.1")
                if ok:
                    body += "\n\n" + self.data.rate_note()
                return self._out("delay_check", f"{body}\n\n{CONDITIONS}", cites)
            body = (f"It depends on when you bought your {plan.title()} plan:\n" +
                    "\n".join(self.data.thresholds_for_delay(minutes, versions)))
            return self._out("delay_check", f"{body}\n\n{CONDITIONS} {self.data.rate_note()}",
                             cites + self._cite("04_faq#4.1"))
        body = (f"A departure delay of {minutes} minutes, plan by plan:\n" +
                "\n".join(self.data.thresholds_for_delay(minutes)))
        return self._out("delay_check", f"{body}\n\n{CONDITIONS} {self.data.rate_note()}", cites)

    def _plan_compare(self, q):
        ql = q.lower()
        named = re.findall(r"\b(basic|standard|premium)\b", ql)
        about_rules = re.search(r"limit|threshold|how long|how many hours|delay (?:needed|required)|minimum delay|"
                                r"how late|payout (?:for|of)|how much (?:does|is|will)", ql)
        if not (re.search(r"compar|difference|differ|versus|\bvs\b|which plan|all (?:the )?plans|"
                          r"plans? (?:offer|available)|what (?:are|is) (?:the|your) plans?|list .*plans?|"
                          r"tell me about (?:the |your )?plans?|types? of plans?|best plan", ql)
                or (named and re.search(r" and |,| or ", ql))
                or (named and about_rules)):
            return None
        rows = []
        versions = [p for p in self.data.plan_versions() if not named or p["plan_name"].lower() in named]
        for p in versions:
            rows.append(f"- {p['plan_name'].title()}{self.data.period_label(p)}: pays {p['payout_amount_usd']} USD"
                        f"{self.data.inr(float(p['payout_amount_usd']))} "
                        f"when the flight departs {int(p['threshold_minutes']) // 60} or more hours late")
        intro = "Here is how our plans compare:" if len({p["plan_name"] for p in versions}) > 1 else \
            f"The {versions[0]['plan_name'].title()} plan:"
        body = (intro + "\n" + "\n".join(rows) +
                "\n\nEvery plan pays its full amount if the flight is cancelled. The payout is a fixed amount, so "
                "it does not increase with a longer delay.\n" + self.data.rate_note())
        return self._out("plan_compare", body, self._cite("01_coverage_and_eligibility#1.3", "04_faq#4.2"))

    def _exclusions_overview(self, q):
        """'What is not covered?' with no specific topic -> every exclusion, one line each."""
        if not re.search(r"not covered|isn'?t covered|aren'?t covered|exclusions?|excluded|don'?t cover|"
                         r"doesn'?t cover|not include", q, re.I):
            return None
        if [t for t in self._content_words(q) if t not in ("exclusion", "include")]:
            return None
        items = [c for c in self.chunks if c.chunk_id.startswith("02_exclusions#")]
        first = lambda c: re.split(r"(?<=[.!?])\s", c.text.strip())[0]
        body = "These are not covered:\n" + "\n".join(f"- {c.section.split(' ', 1)[1]}: {first(c)}" for c in items)
        return self._out("exclusions_overview", body, [items[0].doc_title + " (all sections)"])

    def _coverage_overview(self, q):
        """General 'am I covered / what does it cover / will I get paid' questions with no specifics."""
        if not re.search(r"cover|insur|policy|paid|pay|payout|claim|eligib|qualif|compensat|money", q, re.I):
            return None
        if self._content_words(q):
            return None
        rows = "\n".join(
            f"- {p['plan_name'].title()}{self.data.period_label(p)}: delay of {int(p['threshold_minutes']) // 60} hours "
            f"or more pays {p['payout_amount_usd']} USD{self.data.inr(float(p['payout_amount_usd']))}"
            for p in self.data.plan_versions())
        body = ("Your policy pays a fixed amount when your covered flight is delayed beyond your plan's limit, "
                "or is cancelled. You are covered when all of these are true:\n"
                "- your policy is active on the flight date\n"
                "- you bought it before the flight date\n"
                "- the flight was cancelled, or departed late by at least your plan's limit\n\n"
                f"The limits by plan:\n{rows}\n\n"
                "Tell me your plan and how late the flight was (for example \"Basic, 3 hours 20 minutes\"), "
                "or your policy number, and I'll check it for you. " + self.data.rate_note())
        return self._out("coverage_overview", body,
                         self._cite("01_coverage_and_eligibility#1.2", "01_coverage_and_eligibility#1.3",
                                    "01_coverage_and_eligibility#1.5"))

    def _policy_qa(self, q):
        hits = self.retriever.search(q)
        best = hits[0] if hits else None
        if not best or best[2] < config.MIN_COVERAGE or best[1] <= 0.05:
            return self._out("policy_qa", NOT_FOUND, [], declined=True)
        answer = generate(q, hits)
        declined = answer.strip() == NOT_FOUND
        return self._out("policy_qa", answer, [] if declined else [c.citation for c, _, _ in hits[:1]],
                         declined=declined)
