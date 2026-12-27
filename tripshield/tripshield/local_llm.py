"""Optional local AI model through Ollama (free, runs on the laptop, no API key).

If Ollama is running with the model downloaded, TripShield uses it to understand each question and to
write answers from the policy documents. If Ollama is not installed or not running, `available()` is
False and TripShield uses its rule-based mode: nothing else needs to change.

Setup (once):  install Ollama from https://ollama.com, then run:  ollama pull qwen2.5:3b
Settings:      TRIPSHIELD_LLM=on        switch the model on (it is OFF by default, see ENABLED below)
               OLLAMA_MODEL=llama3.2:3b use another model
               OLLAMA_URL=http://host:11434  use Ollama on another machine
"""
import json
import os
import re
import time
import urllib.request
from typing import Dict, List, Optional

URL = os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/")
MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:3b")
# Off by default: measured on 100 brand-new exam questions, qwen2.5:3b made answers LESS accurate (57-61%)
# than the rule-based mode (72%), because small models paraphrase unfaithfully. Turn it on to experiment,
# ideally with a larger model:  TRIPSHIELD_LLM=on  OLLAMA_MODEL=qwen2.5:7b
ENABLED = os.getenv("TRIPSHIELD_LLM", "off").lower() in ("on", "1", "true", "yes", "auto")

# How to choose between the answer to the original and to the rewritten question:
# "cautious" = rewrite only if clearly more confident; "prefer" = rewrite unless original is clearly better.
PREFER_REWRITE = os.getenv("TRIPSHIELD_AI_CHOICE", "cautious").lower() == "prefer"

_status = {"checked": 0.0, "ok": False}

TYPES = ["policy", "delay_check", "plans", "coverage_overview", "exclusions_overview", "out_of_scope", "smalltalk"]

INSTRUCTIONS = """You are TripShield, the customer assistant for TripShield Flight Delay Cover, a parametric travel
insurance. You answer ONLY from the POLICY below. Reply with a single JSON object and nothing else:
{"type": "...", "answer": "...", "sections": ["1.5"], "plan": null, "delay_minutes": null, "purchase_date": null}

How to choose "type":
- "delay_check": the customer gives how late their flight departed (a number of minutes or hours) and wants to
  know if they qualify. Fill "delay_minutes" (departure delay in minutes; negative if it left early),
  "plan" ("basic", "standard" or "premium" if named) and "purchase_date" (YYYY-MM-DD if a purchase date is
  given; a date without a year is in January 2015 or December 2014). Do NOT use delay_check when the question is
  really about something else (a cancelled or voided policy, a connecting or onward flight, a diverted flight,
  arrival delay, whether a longer delay pays more): use "policy" for those.
- "plans": what the plans are, their thresholds or payout amounts, or comparing plans.
- "coverage_overview": a very general question about what the cover is or does, with no specific situation.
- "exclusions_overview": asks for all the things that are not covered / when there is no payout, in general.
- "out_of_scope": anything the POLICY does not answer: the price of a policy or premium, discounts, baggage
  allowance, booking, rebooking, seats, airline ticket refunds, live or future flight status, weather, visas,
  other topics, jokes, poems. Never guess.
- "smalltalk": greetings, thanks, goodbye, "are you a bot".
- "policy": any other question the POLICY answers.

How to write "answer" (for "policy" and "smalltalk"; may be empty for other types):
- 2 to 5 short, friendly sentences in plain English, using the POLICY's facts and numbers exactly.
- Start with the direct answer (yes / no / the fact), then the condition or detail that matters.
- Synonyms customers use: "voided" or "terminated" policy = CANCELLED policy; "scrapped" or "grounded" flight =
  cancelled flight; "rerouted" = rebooked onto another flight; "compensation", "reimbursement", "money back" =
  payout; "landed in another city" = diverted.
- Never say a claim is approved or will be paid: the payout platform decides from the flight record.
- "sections": the section numbers (like "2.3") your answer is based on, most relevant first.
"""


REWRITE_PROMPT = """Rewrite the customer's message as ONE short, plain-English question about TripShield flight delay
insurance, using the policy's own words. Keep every number, plan name (Basic, Standard, Premium), date, policy ID
and flight number exactly. Do not answer it. Do not add facts. Reply with the question only.

Use these policy words:
- voided / terminated / cancelled policy -> "cancelled policy"
- scrapped / grounded / called off flight -> "cancelled flight"
- rerouted / moved / put on another flight -> "rebooked onto another flight"
- onward / next leg / second leg / multi-city -> "connecting flight"
- landed in another city / sent to another airport -> "diverted flight"
- compensation / reimbursement / money back / claim -> "payout"
- held up / late / stuck on the tarmac -> "departure delay"
- receipts / bills / documents / claim form -> "claim form or documents"

The policy's topics: what the insurance is; who is eligible; delay threshold by plan; how the delay is measured
(departure delay, any cause); cancelled flights and cancellation codes; one flight per policy (flight key);
what TripShield does; delays below the threshold; policy bought on or after the flight date; cancelled or
inactive policies; flights not on the policy (rebooking, connecting); diverted flights; losses not paid (hotel,
meals, baggage, medical, missed connections); missing flight records (manual review); duplicate payouts; no claim
form; how long payment takes; payout amount; payout currency; exchange rates and INR reporting; where the money
is sent; payment status; rule change for the Standard plan; comparing plans; buying at the last minute;
cancelling a policy; checking a payout result; live flight status; whether a longer delay pays more.

If the message is not about this insurance, reply with it unchanged."""


def rewrite(question: str, history: Optional[List[str]] = None) -> Optional[str]:
    """The customer's message as a clear question in the policy's words (None if the model is unavailable)."""
    text = question if not history else ("Earlier questions: " + " | ".join(history[-2:]) +
                                         "\nMessage to rewrite: " + question)
    body = {"model": MODEL, "stream": False, "keep_alive": "30m",
            "messages": [{"role": "system", "content": REWRITE_PROMPT}, {"role": "user", "content": text}],
            "options": {"temperature": 0, "num_ctx": 2048, "num_predict": 60}}
    try:
        req = urllib.request.Request(f"{URL}/api/chat", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            out = json.load(r)["message"]["content"].strip().strip('"').splitlines()[0].strip()
    except Exception:
        return None
    return out if 3 <= len(out) <= 300 else None


def available() -> bool:
    """True when Ollama is reachable and the model is downloaded (checked at most once a minute)."""
    if not ENABLED:
        return False
    if time.time() - _status["checked"] < 60:
        return _status["ok"]
    _status["checked"] = time.time()
    try:
        with urllib.request.urlopen(f"{URL}/api/tags", timeout=2) as r:
            names = [m.get("name", "") for m in json.load(r).get("models", [])]
        _status["ok"] = any(n == MODEL or n == MODEL + ":latest" for n in names)
    except Exception:
        _status["ok"] = False
    return _status["ok"]


def build_context(chunks, plan_rows: List[Dict[str, str]]) -> str:
    policy = "\n\n".join(f"[{c.section.split()[0]}] {c.doc_title} - {c.section}\n{c.text}" for c in chunks)
    plans = "\n".join(f"- {p['plan_name']} ({p['plan_id']}): threshold {p['threshold_minutes']} minutes, payout "
                      f"{p['payout_amount_usd']} USD, valid for policies bought {p['valid_from']} to {p['valid_to']}"
                      for p in plan_rows)
    return f"{INSTRUCTIONS}\nPOLICY:\n{policy}\n\nPLAN VERSIONS:\n{plans}"


def ask(context: str, question: str, history: Optional[List[str]] = None) -> Optional[Dict]:
    """One call: understand the question and, for policy questions, write the answer. None on any failure."""
    text = question if not history else (
        "Earlier questions in this chat, for context only: " + " | ".join(history[-3:]) +
        "\nCurrent question (answer this one): " + question)
    msgs = [{"role": "system", "content": context}, {"role": "user", "content": text}]
    body = {"model": MODEL, "messages": msgs, "stream": False, "format": "json", "keep_alive": "30m",
            "options": {"temperature": 0, "num_ctx": 8192, "num_predict": 300}}
    try:
        req = urllib.request.Request(f"{URL}/api/chat", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            content = json.load(r)["message"]["content"]
        out = json.loads(content)
    except Exception:
        return None
    if not isinstance(out, dict) or out.get("type") not in TYPES:
        return None
    out["sections"] = [s for s in (out.get("sections") or []) if isinstance(s, str) and re.fullmatch(r"\d\.\d", s)]
    return out
