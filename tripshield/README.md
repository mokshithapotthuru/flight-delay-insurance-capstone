# TripShield: AI-Powered Travel Policy Assistant (RAG)

AI component of the capstone **Flight Delay Insurance: Automated Payout Analytics Platform**.
TripShield answers customer questions about flight delay cover **only from our policy documents**,
shows the section each answer came from, and says so when the documents don't contain the answer.
It does not decide or pay claims; the Databricks data project does that.

## How it works (RAG)

```
question ──► router ──┬─► policy ID?      → Gold payout table  + rules  ─┐
                      ├─► flight number?  → historical flights + plans  ─┤
                      ├─► live/future?    → decline (no live data)       ─┤
                      ├─► delay stated?   → compare with plan thresholds ─┼─► answer + sources
                      ├─► compare plans?  → plan versions (SCD2)         ─┤
                      └─► anything else   → RAG:                         ─┘
                             split docs into sections → index → retrieve top 3
                             → too little match? decline : LLM / extractive answer with citation
```

| RAG step | Local version (this repo) | Azure version |
|---|---|---|
| Documents | `docs/*.md` (4 documents, 29 sections) | Same files in Blob Storage or a Unity Catalog Volume |
| Index + search | TF-IDF with synonyms (`tripshield/retriever.py`) | Azure OpenAI embeddings, or **Databricks Vector Search** |
| Answer | Quotes the best sentences (extractive) | **Azure OpenAI** chat model, or a Databricks Foundation Model |
| Chat screen | `app.py` + `web/index.html` | Same app on **Azure App Service**, or the Databricks notebook widget |

## Run it locally (no installs, Python 3.9+)

```bash
python3 app.py
```

Then open http://localhost:8000. Click any example question on the left.

Run the test questions:

```bash
python3 tests/run_eval.py
```

Current result: **38/38 passed** in local mode. See [tests/eval_results.md](tests/eval_results.md).

## Live data

- **Exchange rates are live by default.** Today's USD/EUR to INR rate comes from the European Central Bank
  (frankfurter.dev, no key needed), with ExchangeRate-API as a backup, refreshed hourly. With no internet it
  falls back to `data/exchange_rates.csv`. Questions about a past date (e.g. "the rate on 15 January 2015")
  use the stored table. Set `TRIPSHIELD_LIVE_RATES=0` to switch live rates off (the tests do this).
- **Live flight status is optional.** Get a free key at https://aviationstack.com (100 lookups a month), then
  set `AVIATIONSTACK_API_KEY` before starting the app. Questions like "Is flight AI 101 delayed today?" then
  show today's status and compare the delay with each plan. Without a key, flight lookups use the
  January 2015 historical records. (This route is tested with a simulated response, not yet with a real key.)
- **Follow-up questions** ("will I get it?", "what about Premium?") are read together with the customer's
  previous question; the chat screen sends the last 5 questions with each request.

## Switch on Azure OpenAI (generative answers + embeddings)

1. Create an Azure OpenAI resource and deploy a chat model (e.g. `gpt-4o-mini`) and an embedding model (e.g. `text-embedding-3-small`).
2. Set these environment variables, then start the app again:

```bash
export AZURE_OPENAI_ENDPOINT="https://<your-resource>.openai.azure.com"
export AZURE_OPENAI_API_KEY="<key>"
export AZURE_OPENAI_DEPLOYMENT="gpt-4o-mini"
export AZURE_OPENAI_EMBED_DEPLOYMENT="text-embedding-3-small"
```

The header in the chat screen changes to "Azure OpenAI (generative RAG)". The decline check still runs
before the model is called, and the system prompt tells the model to answer only from the retrieved sections.

## Deploy the chat screen to Azure App Service

```bash
az webapp up --name tripshield-<team> --runtime "PYTHON:3.11" --sku B1
```

```bash
az webapp config set --name tripshield-<team> --resource-group <rg> --startup-file "python app.py --host 0.0.0.0 --port 8000"
```

```bash
az webapp config appsettings set --name tripshield-<team> --resource-group <rg> --settings WEBSITES_PORT=8000 AZURE_OPENAI_ENDPOINT=... AZURE_OPENAI_API_KEY=... AZURE_OPENAI_DEPLOYMENT=...
```

## Azure Databricks version

[databricks/tripshield_rag_databricks.py](databricks/tripshield_rag_databricks.py) is a Databricks notebook
that loads the same documents into a Delta table, builds a **Vector Search** index, answers with a served
chat model, looks up policy IDs in `gold.payout_eligibility`, and runs the test questions.
It has not been run yet; it needs a workspace with Vector Search and Model Serving.

## Project layout

```
docs/        4 policy documents: coverage & eligibility, exclusions, payout & currency, FAQ
data/        airlines.csv, plans_history.csv, exchange_rates.csv*, flights_sample.csv*, gold_payout_sample.csv*
tripshield/  knowledge.py (split), retriever.py (index/search), llm.py (answer), data_tools.py, assistant.py (router)
app.py, web/ chat screen
tests/       test_questions.json (38 questions), run_eval.py, eval_results.md
databricks/  Azure Databricks notebook (Vector Search + Model Serving)
scripts/     make_sample_data.py
USE_CASES.md 10 AI use cases + the test question list
```

\* **Stand-in data.** `flights_sample.csv` has Kaggle's column names but synthetic values, and
`gold_payout_sample.csv` imitates the Gold table, and `exchange_rates.csv`
holds synthetic daily USD/EUR-to-INR rates (same columns as the data project's file, so you can drop that file in instead). Before presenting, replace them with the real
January 2015 Kaggle sample and an export of `gold.payout_eligibility` from the data project, then update
the flight and policy IDs in `tests/test_questions.json`.
