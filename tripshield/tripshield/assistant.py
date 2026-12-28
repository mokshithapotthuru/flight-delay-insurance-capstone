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

from . import config, local_llm
from .data_tools import HIST_NOTE, DataTools, _hm, _nice
from .knowledge import load_chunks
from .llm import NOT_FOUND, generate
from .matcher import Matcher
from .retriever import build_retriever, tokenize

PLAN_NAMES = {"PL01": "BASIC", "PL02": "STANDARD", "PL03": "PREMIUM"}
WORD_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
            "nine": 9, "ten": 10, "half an": 0.5, "an": 1, "a": 1}

FLIGHT_RE = re.compile(r"\b([A-Z][A-Z0-9]|[0-9][A-Z])\s?-?\s?(\d{1,4})\b")
# lower-case flights: "flight ua 1962", "flight no 6e 2134", or glued "ua1962"
FLIGHT_LC_RE = re.compile(r"\bflight\s+(?:no\.?\s*|number\s*)?([a-z][a-z0-9]|[0-9][a-z])\s?-?\s?(\d{1,4})\b"
                          r"|\b([a-z]{2})(\d{2,4})\b", re.I)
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
    m = re.search(r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+and\s+a\s+half\s+hours?\b", text, re.I)
    if m:
        n = m.group(1).lower()
        return int((float(WORD_NUM.get(n, n)) + 0.5) * 60)
    if re.search(r"\bhalf an? hour\b", text, re.I):
        return 30
    m = HOURS_RE.search(text)
    if m:
        n = m.group(1).lower()
        hours = float(WORD_NUM.get(n, n)) if n in WORD_NUM else float(n)
        return int(hours * 60) + int(m.group(2) or 0)
    m = MINS_RE.search(text)
    return int(m.group(1)) if m else None


BOT_Q = r"\b(are you a (bot|robot|human|real person)|real person or|is this a bot|am i (talking|chatting) to)\b"
SMALLTALK = [
    (r"^(hi+|hello+|hey+|hai|hlo|yo+|sup|hiya|namaste|good (morning|afternoon|evening))\b", "Hello! I'm TripShield. Ask me anything "
     "about your flight delay cover: whether a delay or cancellation qualifies, what's not covered, payout amounts, "
     "currency and timing. I can also check a flight number or your policy ID."),
    (r"\b(thank|thanks|thx|thnx|thanx|tq|ty)\b", "You're welcome! Anything else about your cover?"),
    (r"^(bye|goodbye|see you|cya)\b", "Goodbye, and safe travels!"),
    (r"^(ok|okay|k|fine|cool|great|nice|got it|alright|hmm+)[!. ]*$", "Great. Is there anything else I can help with?"),
    (r"\bhow are you\b", "I'm doing well, thanks for asking! How can I help with your flight delay cover?"),
    (BOT_Q,
     "I'm TripShield, an automated assistant. I answer from TripShield's policy documents and data, and I'll tell "
     "you when something is outside them; for anything else, our customer support team can help."),
    (r"^(help|what can you do|who are you|what are you|what do you do)\b", "I'm TripShield, the assistant for your "
     "flight delay cover. I can:\n- explain what is and isn't covered\n- check a delay against your plan "
     "(e.g. \"Basic plan, 3 hours 20 minutes late\")\n- compare plans and payout amounts\n- explain payout "
     "timing and currency, with today's exchange rate\n- look up a flight (e.g. UA 1962) or your policy ID "
     "(e.g. POL00048)"),
]
ACTION_REQUEST_RE = re.compile(
    r"\b(can|could|will|would|pls|please|how (?:do|can) i|i want to|help me)\s+(you\s+)?(please\s+)?"
    r"(re-?book|book|change|upgrade|reschedule|refund)\s+(me|my|a|the|to)\b"
    r"|^(please\s+)?(book|re-?book|reschedule|upgrade)\b|\bpnr\b|\bticket refund|refund (?:of|for|on) (?:my |the )?"
    r"(?:air )?ticket|\b(?:seat|window seat|aisle seat|lounge|wifi)\b"
    r"|\b(?:write|compose|tell)\b.{0,20}\b(?:poem|joke|story|song|essay|rap)\b", re.I)
# the price of a policy is not in our documents ("premium" here means the price, not the plan)
PRICE_RE = re.compile(r"\b(price|pricing|how much (?:do|does|will|is) (?:it|the policy|the plan|a policy|the cover|"
                      r"tripshield|this insurance) cost|(?:policy|plan|insurance|cover|tripshield) cost|"
                      r"cost of (?:the |a )?(?:policy|plan|insurance|cover)|premium (?:amount|price|cost)\b|"
                      r"the premium (?:for|of)\b|how much is the premium\b|discount|coupon|promo)", re.I)
# "which policy did I take?": we cannot know who is asking, so ask for the policy ID
MY_POLICY_RE = re.compile(
    r"\b(?:which|what)\s+(?:is\s+)?(?:policy|plan|cover|insurance)\s+(?:did i|have i|do i have|am i|i (?:took|have|bought))\b"
    r"|\b(?:which|what)\s+(?:is|was)\s+my\s+(?:policy|plan)\b"
    r"|^(?:please\s+)?(?:show|check|find|see|view|tell me)\s+(?:me\s+)?(?:about\s+)?my\s+(?:policy|plan)(?:\s+(?:details?|status|number|id))?\W*$"
    r"|^(?:what(?:'s| is)\s+)?my\s+(?:policy|plan)(?:\s+(?:details?|status|number|id))?\W*$", re.I)
PAY_TIME_RE = re.compile(r"^when\s+(?:will|do|would|can)\s+(?:i|we)\s+(?:get|receive)\s+(?:paid|(?:my|the)\s+(?:money|payout|payment))\W*$", re.I)
ASK_ID = ("I can't tell which policy you bought from this chat alone. Please type your policy ID "
          "(for example POL00048). It is on your confirmation email, and I'll show the plan and payout status.")
# common questions the rules used to get wrong: (pattern, section to cite, direct answer)
FAQ = [(re.compile(rx, re.I), sec, text) for rx, sec, text in [
    (r"^(what is|tell me about|explain) (this|the|your|tripshield)( flight delay)? (insurance|cover|policy)\W*$", "1.1",
     "TripShield Flight Delay Cover pays a fixed amount if your covered flight is cancelled, or delayed by at least your plan's limit. You don't need to prove a loss or send receipts."),
    (r"^am i (covered|eligible)( (under|by|for) (the|my|this) (policy|plan|cover|insurance|payout))?\W*$", "1.2",
     "You qualify if your policy was active, you bought it before the flight date, and the flight was cancelled or its departure delay reached your plan's limit. To check your own, type your policy ID (for example POL00048)."),
    (r"^how (do|can) (i|we) (claim|file a claim|apply for (a |the )?(payout|claim))\W*$", "3.1",
     "You don't need to claim. Payouts are automatic, with no forms or documents: your policy is matched to the official flight record after the flight date."),
    (r"\bcancel\w*\b.*\b(weather|storm|fog|strikes?|air traffic)\b|\b(weather|storm|fog|strikes?|air traffic)\b.*\bcancel(led|lation|ed|ation)\b", "1.5",
     "Yes. A cancelled flight is covered under every plan, whatever the reason, including weather or a strike. Your policy must be active and bought before the flight date."),
    (r"\b(weather|storm|fog|rain|snow|strikes?|air traffic)\b.*\b(cover\w*|delay\w*|cancel\w*|paid|payout)\b|\b(cover\w*|delay\w*|cancel\w*)\b.*\b(weather|storm|fog|strikes?|air traffic)\b|^(what about )?(weather|strikes?)\W*$", "1.4",
     "Yes. The cause of a delay doesn't matter: weather, airline, air traffic or any other reason is covered the same way. Your departure delay still has to reach your plan's limit. Cancellations are covered too, including for weather or a strike."),
    (r"^how much (will|do|would|can) (i|we) (get|receive|be paid)\W*$", "3.3",
     "It depends on your plan: Basic pays 40 USD, Standard 60 USD and Premium 100 USD."),
    (r"^(what is|what's|tell me about|explain) (the )?(basic|standard|premium) plan\W*$", "1.3", ""),
    (r"^why (was|am|have|did) i (not |n't )?(been )?(paid|get paid|receive)|^why (wasn't|haven't|didn't) i", "1.2",
     "Please type your policy ID (for example POL00048) so I can check. Common reasons: the delay was below your plan's limit, the policy was cancelled, or it was bought on or after the flight date."),
    (r"\b(contact|call|email|phone number|helpline)\b.*\b(support|you|customer)\b|\b(customer care|support number|helpline)\b", "3.7",
     "Our policy documents don't list a phone number or email. If an eligible payout hasn't arrived after 30 days, contact customer support with your policy ID."),
    (r"^(my )?flight (is|was|got) (late|delayed)\W*$", "1.3",
     "Sorry about the delay. How late did it depart, and which plan do you have? For example: \"Standard plan, 2 hours 30 minutes\"."),
]]
PLAN_TEXT = {"basic": "The Basic plan pays 40 USD when your departure delay is 3 hours or more, or the flight is cancelled.",
             "standard": "The Standard plan pays 60 USD when your departure delay reaches its limit: 2 hours if bought from 10 January 2015, 3 hours if bought earlier. Cancellations are covered too.",
             "premium": "The Premium plan pays 100 USD when your departure delay is 2 hours or more, or the flight is cancelled."}
EXACT_ROUTES = {"my_policy", "policy_lookup", "flight_lookup", "live_flight", "live_status", "currency", "airline_lookup",
                "delay_insights", "delay_check", "out_of_scope", "smalltalk"}
KNOWLEDGE_MIN = 0.34
PHRASING_MIN = 0.3           # the question's wording must resemble a known way of asking          # below this combined score, decline rather than guess
DECLINE_HELP = (" I can help with your flight delay cover: delays and cancellations, what's not covered, plans "
                "and payout amounts, payout timing and currency, a flight number or your policy ID.")


class TripShield:
    def __init__(self):
        self.chunks = load_chunks()
        self.retriever = build_retriever(self.chunks)
        self.data = DataTools()
        self.by_id = {c.chunk_id: c for c in self.chunks}
        self.matcher = Matcher(doc_texts=[c.text for c in self.chunks])
        self.section_chunk = {f"section:{c.section.split()[0]}": c for c in self.chunks}
        self.ai_context = local_llm.build_context(self.chunks, self.data.plan_versions())

    # ------------------------------------------------------------------ public
    def ask(self, question: str, history: Optional[List[str]] = None) -> Dict:
        """history = the customer's earlier questions in this chat, oldest first."""
        q = question.strip()
        if MY_POLICY_RE.search(q) and not POLICY_RE.search(q):
            return self._out("my_policy", ASK_ID, [])
        fixed = self.matcher.correct(q) if q else q
        if not POLICY_RE.search(fixed) and parse_delay_minutes(fixed) is None:
            for rx, sec, text in FAQ:
                if rx.search(fixed):
                    plan = self._plan_in(fixed)
                    return self._out("policy_qa", text or PLAN_TEXT[plan.lower()],
                                     self._cite(self.section_chunk[f"section:{sec}"].chunk_id))
        if PAY_TIME_RE.search(q):
            q = "How long does payment take?"
            history = None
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
        q = self.matcher.correct(q)                     # "cancled" -> cancelled, "premuim" -> premium
        small = self._smalltalk(q)
        if small:
            return small
        weather_only = re.search(r"\b(weather|forecast|temperature|rain|snow)\b", q, re.I) and not re.search(
            r"delay|late|cancel|cover|flight|payout|pay|compensat|insur|claim|policy", q, re.I)
        if (PRICE_RE.search(q) and not re.search(r"payout|pay out|compensation|paid", q, re.I)) or \
                ACTION_REQUEST_RE.search(q) or weather_only:
            res = self._out("out_of_scope", NOT_FOUND + DECLINE_HELP, [], declined=True)
            res["understood_as"] = q
            return res
        res = self._understand(q)
        if local_llm.available() and res["intent"] not in EXACT_ROUTES:
            # the local model rewrites unusual wording in the policy's words; the rules answer both versions
            rw = local_llm.rewrite(q, history)
            if rw and rw.lower().strip("?") != q.lower().strip("?"):
                rw = self.matcher.correct(rw)
                alt = self._understand(rw)
                # prefer the rewrite (policy wording) unless the original answer is clearly more confident
                margin = -0.15 if local_llm.PREFER_REWRITE else 0.1
                if not alt["declined"] and self._confidence(alt) > self._confidence(res) + margin:
                    alt["rewritten_as"] = rw
                    res = alt
            if res["declined"] and res["intent"] == "policy_qa":
                res = self._ai_answer(q, history) or res       # last resort: model answer citing a section
        res["understood_as"] = q
        return res

    def _understand(self, q):
        """The rule-based pipeline: exact data routes, then plans/overviews, two-part questions, knowledge."""
        for route in (self._policy_lookup, self._flight_lookup, self._live_status, self._delay_insights,
                      self._airline_lookup, self._currency, self._delay_check, self._plan_compare,
                      self._exclusions_overview, self._coverage_overview):
            res = route(q)
            if res:
                return res
        return self._multi_part(q) or self._knowledge(q)

    @staticmethod
    def _confidence(res) -> float:
        if res["declined"]:
            return 0.0
        return {"policy_qa": res.get("score", 0.5), "multi_part": 0.7, "plan_compare": 0.8,
                "coverage_overview": 0.6, "exclusions_overview": 0.6, "smalltalk": 0.9}.get(res["intent"], 1.0)

    @property
    def mode(self) -> str:
        if local_llm.available():
            return f"Local AI model ({local_llm.MODEL} via Ollama)"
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
        lines.append(f"\nRecorded status: {p['recon_status']}.")
        return self._out("policy_lookup", "".join(lines),
                         ["Payout records"] + self._cite("01_coverage_and_eligibility#1.2", "04_faq#4.1"))

    def _flight_lookup(self, q):
        if LIVE_RE.search(q) and not config.AVIATIONSTACK_API_KEY and not parse_date(q):
            return None                                   # "is UA 1962 on time tonight?" -> no live data
        found = [(m.group(1), m.group(2)) for m in FLIGHT_RE.finditer(q)]
        for m in re.finditer(r"\b([a-z][a-z0-9]|[0-9][a-z])\s?-?\s?(\d{2,4})\b(?!\s*(?:h|hours?|hrs?|min\w*|m\b|usd|"
                             r"eur|inr|rs|rupees?|dollars?|euros?|days?|%))", q):
            if self.data.airline_name(m.group(1).upper()):
                found.append((m.group(1), m.group(2)))
        for m in FLIGHT_LC_RE.finditer(q):
            code, num = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
            if self.data.airline_name(code.upper()) or m.group(1):
                found.append((code, num))
        for code, num in found:
            code = code.upper()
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

    def _live_status(self, q, force=False):
        if force or (LIVE_RE.search(q) and re.search(r"delay|status|on time|late|depart|arriv|cancel|weather|"
                                                     r"track|where is", q, re.I)):
            if config.AVIATIONSTACK_API_KEY:
                return self._out("live_status",
                                 "I can check live status for a specific flight. Please give me the flight number, "
                                 "for example \"Is flight AI 101 delayed today?\". I can't predict future delays.",
                                 self._cite("04_faq#4.6"))
            return self._out("live_status",
                             "I cannot give live or future flight status, and I cannot predict delays. My flight "
                             "information covers historical records from January 2015 only. For your upcoming "
                             "flight, please check your airline's website or app.",
                             self._cite("04_faq#4.6"), declined=True)
        return None

    def _delay_insights(self, q):
        ql = q.lower()
        if re.search(r"\bwill\b|coming|next (week|month|year)|this (christmas|weekend|month)|tomorrow|predict", ql):
            return None
        if not re.search(r"\b(most|worst|highest|least|best|top|which airlines?|which routes?|which airports?|"
                         r"hotspots?|ranking|rank)\b", ql):
            return None
        if not re.search(r"delay|cancel|late|disrupt|reliab|punctual", ql):
            return None
        if "route" in ql:
            body = "Routes with the most disruption in our records:\n" + "\n".join(self.data.route_stats())
        elif "airport" in ql:
            body = "Departure airports with the most disruption in our records:\n" + "\n".join(self.data.airport_stats())
        else:
            body = "Airlines with the highest share of disrupted flights in our records:\n" + \
                   "\n".join(self.data.airline_stats())
        return self._out("delay_insights", f"{body}\n\n{HIST_NOTE} It does not reflect how airlines perform today.",
                         ["Flight records, January 2015"])

    def _airline_lookup(self, q):
        if not re.search(r"airline|carrier|iata|code|\bwho is\b|\bwhat is\b", q, re.I):
            return None
        codes = [w.upper() for w in re.findall(r"\b([A-Za-z][A-Za-z0-9]|[0-9][A-Za-z])\b", q)
                 if self.data.airline_name(w.upper()) and (w.isupper() or re.search(r"code|means|name|which", q, re.I))]
        if codes and not re.search(r"\d{2,}", q):
            c = codes[0]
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
        if re.search(r"currenc", ql) and re.search(r"convert|support|available|list|exchange between", ql) and not am:
            return self._out("currency", "I convert between US dollars (USD), euros (EUR) and Indian rupees (INR): "
                             "payouts are paid in your policy currency (USD, EUR or INR), and I can show any amount "
                             "in all three. " + self.data.rate_note(), self._cite("03_payout_and_currency#3.4"))
        wants_rate = re.search(r"exchange rate|conversion rate|\brates?\b", ql) or \
            len({CUR_WORDS[w] for w in re.findall(CUR_RE, ql)}) >= 2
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
        dp = 2 if live else 4                             # stored daily rates are shown exactly as recorded
        rate_line = f"(1 USD = ₹{usd_r:.{dp}f}, 1 EUR = ₹{eur_r:.{dp}f})"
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
            body = (f"{heading}:\n- 1 USD (US dollar) = ₹{usd_r:.{dp}f} INR\n- 1 EUR (euro) = ₹{eur_r:.{dp}f} INR\n"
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
        ql = q.lower()
        story = re.search(r"tarmac|before take ?off|took off|stuck|sat (on|in)|waited|left|departed|early", ql)
        if minutes is None or not (re.search(r"delay|late|wait|paid|pay|payout|covered|qualif|eligible|claim|get anything",
                                             ql) or story or self._plan_in(q)):
            return None
        if re.search(r"\bearly\b", ql) and not re.search(r"\blate\b|delay", ql):
            minutes = -minutes                            # "left 20 min early"
        if re.search(r"arriv|landed|landing", ql) and (not re.search(r"depart|took off|left", ql) or "on time" in ql):
            return None                                   # "landed late" -> how delay is measured (1.4)
        if re.search(r"policy\b.{0,30}\b(cancel|void|terminat)|status\b.{0,20}\b(cancel|void)|"
                     r"(cancel|void|terminat)\w*\s+(?:my\s+)?(?:tripshield\s+)?(?:policy|cover|insurance)|"
                     r"onward|connecting|second leg|other leg|return flight|rerouted|rebooked|divert", ql):
            return None                                   # cancelled policy (2.3)
        values = {parse_delay_minutes(m.group(0)) for m in HOURS_RE.finditer(ql)} | \
            {int(x) for x in MINS_RE.findall(HOURS_RE.sub(" ", ql))}
        if len(values) >= 2 or \
                re.search(r"more money|bigger|more than|extra money|increase|double|instead of|pay more|extra", ql):
            return None                                   # longer delay, more money? (4.7)
        plan = self._plan_in(q)
        bought = None
        m = re.search(r"(?:bought|purchased|took out|got)\b(.{0,50})", q, re.I)
        if m:
            bought = parse_date(m.group(1))
            if bought is None and re.search(r"\bdec(ember)?\b|\b2014\b", m.group(1), re.I):
                bought = date(2014, 12, 15)               # any December 2014 date is before the rule change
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

    def _plan_compare(self, q, force=False):
        ql = q.lower()
        named = re.findall(r"\b(basic|standard|premium)\b", ql) + \
            [{"pl01": "basic", "pl02": "standard", "pl03": "premium"}[c] for c in re.findall(r"\bpl0[123]\b", ql)]
        if not force and parse_delay_minutes(q) is not None and not re.search(r"compar|difference", ql):
            return None
        if re.search(r"\bpl0[123]\b", ql):
            force = True
        about_rules = re.search(r"limit|threshold|how long|how many hours|delay (?:needed|required)|minimum delay|"
                                r"how late|payout (?:for|of)|how much (?:does|is|will)", ql)
        if not force and re.search(r"rule|chang|before the|purchase date|bought (?:it )?(?:on|before|in)", ql) \
                and not re.search(r"compar|difference", ql):
            return None                                   # which rule applies (4.1)
        plan_ctx = named or re.search(r"\bplans?\b", ql)
        if not (re.search(r"compar|difference between|which plan|all (?:the )?plans|"
                          r"plans? (?:offer|available)|what (?:are|is) (?:the|your) plans?|list .*plans?|"
                          r"tell me about (?:the |your )?plans?|types? of plans?|best plan", ql)
                or (plan_ctx and re.search(r"\bdiffer|versus|\bvs\b", ql))
                or (named and re.search(r" and |,| or ", ql))
                or (named and about_rules) or force):
            return None
        rows = []
        versions = [p for p in self.data.plan_versions() if not named or p["plan_name"].lower() in named]
        for p in versions:
            rows.append(f"- {p['plan_name'].title()}{self.data.period_label(p)}: pays {p['payout_amount_usd']} USD"
                        f"{self.data.inr(float(p['payout_amount_usd']))} "
                        f"when the departure delay is {int(p['threshold_minutes'])} minutes "
                        f"({int(p['threshold_minutes']) // 60} hours) or more")
        intro = "Here is how our plans compare:" if len({p["plan_name"] for p in versions}) > 1 else \
            f"The {versions[0]['plan_name'].title()} plan:"
        body = (intro + "\n" + "\n".join(rows) +
                "\n\nEvery plan pays its full amount if the flight is cancelled. The payout is a fixed amount, so "
                "it does not increase with a longer delay.\n" + self.data.rate_note())
        return self._out("plan_compare", body, self._cite("01_coverage_and_eligibility#1.3", "04_faq#4.2"))

    def _exclusions_overview(self, q, force=False):
        """'What is not covered?' with no specific topic -> every exclusion, one line each."""
        if not force and not re.search(r"not covered|isn'?t covered|aren'?t covered|exclusions?|excluded|don'?t cover|"
                         r"doesn'?t cover|not include|will not (?:you )?pay|won'?t (?:you )?pay|not (?:get|be) paid|"
                         r"(?:do|does|will|would) (?:you |they )?not (?:get|pay)|catches|fine print", q, re.I):
            return None
        if not force and [t for t in self._content_words(q) if t not in ("exclusion", "include")]:
            return None
        items = [c for c in self.chunks if c.chunk_id.startswith("02_exclusions#")]
        line = lambda c: self.matcher.answer(f"section:{c.section.split()[0]}") or c.text
        body = "These are not covered:\n" + "\n".join(f"- {c.section.split(' ', 1)[1]}: {line(c)}" for c in items)
        return self._out("exclusions_overview", body, [items[0].doc_title + " (all sections)"])

    def _coverage_overview(self, q, force=False):
        """General 'am I covered / what does it cover / will I get paid' questions with no specifics."""
        if not force and re.search(r"\b(not|never|no|except|exclu)", q, re.I):
            return None
        if not force and not re.search(r"cover|insur|policy|paid|pay|payout|claim|eligib|qualif|compensat|money", q, re.I):
            return None
        if not force and self._content_words(q):
            return None
        rows = "\n".join(
            f"- {p['plan_name'].title()}{self.data.period_label(p)}: delay of {int(p['threshold_minutes']) // 60} hours "
            f"or more pays {p['payout_amount_usd']} USD{self.data.inr(float(p['payout_amount_usd']))}"
            for p in self.data.plan_versions())
        body = ("Your policy pays a fixed amount when your covered flight is delayed beyond your plan's delay "
                "threshold, or is cancelled. You don't need to file a claim. You are covered when all of these are true:\n"
                "- your policy is ACTIVE on the flight date\n"
                "- you bought it before the flight date\n"
                "- the flight was cancelled, or its departure delay was at least your plan's threshold\n\n"
                f"Delay thresholds by plan:\n{rows}\n\n"
                "Tell me your plan and how late the flight was (for example \"Basic, 3 hours 20 minutes\"), "
                "or your policy number, and I'll check it for you. " + self.data.rate_note())
        return self._out("coverage_overview", body,
                         self._cite("01_coverage_and_eligibility#1.2", "01_coverage_and_eligibility#1.3",
                                    "01_coverage_and_eligibility#1.5"))

    def _ai_answer(self, q, history=None):
        """Last resort when the rules would decline: the model may answer, but only from a cited policy section."""
        out = local_llm.ask(self.ai_context, q, history)
        if not out or out["type"] != "policy":
            return None
        answer = (out.get("answer") or "").strip()
        sources = [self.section_chunk[f"section:{s}"].citation for s in out["sections"]
                   if f"section:{s}" in self.section_chunk][:2]
        if not answer or not sources:
            return None
        res = self._out("policy_qa", answer, sources)
        res["answered_by"] = "local AI model"
        return res

    def _smalltalk(self, q):
        ql = q.lower().strip()
        if len(ql.split()) > 6 and not re.search(BOT_Q, ql):
            return None
        for pat, reply in SMALLTALK:
            if re.search(pat, ql):
                rest = re.sub(pat, "", ql).strip(" !.,?")
                # "hi, is a cancelled flight covered?" -> answer the question, not the greeting
                if len(tokenize(rest)) >= 2 and not pat.startswith("^(help"):
                    return None
                return self._out("smalltalk", reply, [])
        return None

    def _knowledge(self, q):
        """Answer from the trained knowledge bank + the policy documents."""
        if ACTION_REQUEST_RE.search(q):        # asks us to book/rebook/change/refund a ticket: not our job
            return self._out("policy_qa", NOT_FOUND + DECLINE_HELP, [], declined=True)
        ex = {t: s for t, s, _ in self.matcher.match(q, top=8)}
        doc = {}
        for c, sim, cov in self.retriever.search(q, k=5):
            doc[f"section:{c.section.split()[0]}"] = min(1.0, sim * (0.5 + cov))
        boost = self.matcher.boosts(q)
        scores = {t: ex.get(t, 0.0) + 0.3 * doc.get(t, 0.0) + boost.get(t, 0.0) for t in set(ex) | set(doc) | set(boost)}
        if not scores:
            return self._out("policy_qa", NOT_FOUND + DECLINE_HELP, [], declined=True)
        best = max(sorted(scores), key=lambda t: round(scores[t], 3))
        # ties go to the general answers (overview / out of scope), then alphabetically: same result every run
        best_ex = max(sorted(ex), key=lambda t: (round(ex[t], 3), not t.startswith("section:"))) if ex else None
        if best_ex == "out_of_scope" and ex[best_ex] >= 0.3 and not boost:
            best = "out_of_scope"                 # closest to a question we must decline
        elif best_ex in ("coverage_overview", "exclusions_overview", "plan_info") and ex[best_ex] >= 0.5:
            best = best_ex                        # general questions: no document bonus for the overview answers
        if not boost.get(best) and ex.get(best, 0.0) < PHRASING_MIN:
            best = "out_of_scope"                 # only a shared word or two with the documents: don't guess
        if best == "out_of_scope" or scores[best] < KNOWLEDGE_MIN:
            return self._out("policy_qa", NOT_FOUND + DECLINE_HELP, [], declined=True)
        if best == "coverage_overview":
            return self._coverage_overview(q, force=True)
        if best == "exclusions_overview":
            return self._exclusions_overview(q, force=True)
        if best == "plan_info":
            return self._plan_compare(q, force=True)
        if best == "smalltalk":
            return self._out("smalltalk", SMALLTALK[0][1], [])
        chunk = self.section_chunk.get(best)
        if best == "section:4.6":
            return self._live_status("live flight status", force=True)
        if config.llm_enabled() and chunk:
            answer = generate(q, [(chunk, 1.0, 1.0)])
            if answer.strip() == NOT_FOUND:
                return self._out("policy_qa", NOT_FOUND + DECLINE_HELP, [], declined=True)
            answer = re.sub(r"\n*\s*Source:.*$", "", answer, flags=re.S).strip()
        else:
            answer = self.matcher.answer(best) or (chunk.text if chunk else "")
        plan = self._plan_in(q)
        if plan and best in ("section:3.3", "section:4.7", "section:1.5", "section:2.1"):
            v = self.data.version_for(plan, None)[-1]
            answer += (f"\n\nOn the {plan.title()} plan that fixed payout is {v['payout_amount_usd']} USD"
                       f"{self.data.inr(float(v['payout_amount_usd']))}, for a delay of {v['threshold_minutes']} "
                       "minutes or more.")
        res = self._out("policy_qa", answer, [chunk.citation] if chunk else [])
        res["score"] = round(scores[best], 3)
        return res

    def _multi_part(self, q):
        """'Is a cancellation covered and how long does payment take?' -> answer both parts."""
        parts = [p.strip() for p in re.split(r"\?|;|,?\s*\band\s+(?=(?:what|how|is|are|can|do|does|will|when|which|"
                                             r"where|why|who)\b)", q, flags=re.I) if p and p.strip()]
        parts = [p for p in parts if len(p.split()) >= 3]
        if len(parts) < 2:
            return None
        answers, sources, seen = [], [], set()
        for p in parts[:3]:
            r = self.ask(p)
            if r["declined"] or r["answer"] in seen:
                continue
            seen.add(r["answer"])
            answers.append(r["answer"])
            sources += [x for x in r["sources"] if x not in sources]
        if len(answers) < 2:
            return None
        return self._out("multi_part", "\n\n".join(answers), sources)

    def _policy_qa(self, q):
        hits = self.retriever.search(q)
        best = hits[0] if hits else None
        if not best or best[2] < config.MIN_COVERAGE or best[1] <= 0.05:
            return self._out("policy_qa", NOT_FOUND, [], declined=True)
        answer = generate(q, hits)
        declined = answer.strip() == NOT_FOUND
        return self._out("policy_qa", answer, [] if declined else [c.citation for c, _, _ in hits[:1]],
                         declined=declined)
