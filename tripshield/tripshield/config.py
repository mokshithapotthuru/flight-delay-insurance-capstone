"""Paths and settings. Azure OpenAI is optional: set the env vars to switch it on."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCS_DIR = Path(os.getenv("TRIPSHIELD_DOCS_DIR", ROOT / "docs"))
DATA_DIR = Path(os.getenv("TRIPSHIELD_DATA_DIR", ROOT / "data"))

FLIGHTS_CSV = DATA_DIR / "flights_sample.csv"
AIRLINES_CSV = DATA_DIR / "airlines.csv"
PLANS_CSV = DATA_DIR / "plans_history.csv"
GOLD_CSV = DATA_DIR / "gold_payout_sample.csv"
RATES_CSV = DATA_DIR / "exchange_rates.csv"

# Live data. Exchange rates: on by default (falls back to data/exchange_rates.csv when offline).
LIVE_RATES = os.getenv("TRIPSHIELD_LIVE_RATES", "1") != "0"
# Live flight status (optional): a free key from https://aviationstack.com switches it on.
AVIATIONSTACK_API_KEY = os.getenv("AVIATIONSTACK_API_KEY", "")

# Retrieval
TOP_K = 3
# Share of the question's important words that must appear in the best section.
# Below this, TripShield says the documents do not contain the answer.
MIN_COVERAGE = 0.5

# Azure OpenAI (optional). If all three are set, answers are written by the LLM
# from the retrieved sections; otherwise TripShield quotes the sections directly.
AZURE_OPENAI_ENDPOINT = os.getenv("AZURE_OPENAI_ENDPOINT", "").rstrip("/")
AZURE_OPENAI_API_KEY = os.getenv("AZURE_OPENAI_API_KEY", "")
AZURE_OPENAI_DEPLOYMENT = os.getenv("AZURE_OPENAI_DEPLOYMENT", "")          # chat model, e.g. gpt-4o-mini
AZURE_OPENAI_EMBED_DEPLOYMENT = os.getenv("AZURE_OPENAI_EMBED_DEPLOYMENT", "")  # e.g. text-embedding-3-small
AZURE_OPENAI_API_VERSION = os.getenv("AZURE_OPENAI_API_VERSION", "2024-06-01")


def llm_enabled() -> bool:
    return bool(AZURE_OPENAI_ENDPOINT and AZURE_OPENAI_API_KEY and AZURE_OPENAI_DEPLOYMENT)
