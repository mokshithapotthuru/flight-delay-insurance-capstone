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

Then open http://localhost:8000.

### The screens

| Screen | What you can do |
|---|---|
| Overview | Animated summary, live INR rate, shortcuts to every screen |
| Assistant | Ask in your own words; answers cite the policy section (click it to read it), follow-up suggestions, voice input |
| Delay checker | Pick a plan, drag the delay slider, set dates: a gauge shows the verdict and the payout in USD, EUR and INR |
| Plans | Plan cards, and a slider that shows which Standard rule applies to your purchase date (SCD Type 2 history) |
| My policy | Enter a policy ID (e.g. POL00048) to follow it from purchase to payout, step by step |
| Flights & insights | Most-disrupted airlines, airports and routes; search any flight and check its delay |
| Currency | USD/EUR to INR converter at today's rate, and the stored rate history chart |
| Policy library | Search and read all 29 policy sections |

Shortcuts: Ctrl/Cmd+K opens the command palette, keys 1-8 switch screens, the moon button switches dark mode.
The page talks to these endpoints in `app.py`: `/api/ask`, `/api/check`, `/api/policy`, `/api/flights`,
`/api/insights`, `/api/plans`, `/api/rates`, `/api/docs`, `/api/info`.

Run the test questions:

```bash
python3 tests/run_eval.py
```

Current result: **38/38 passed** in local mode. See [tests/eval_results.md](tests/eval_results.md).

## Free local AI model (Ollama): experimental, off by default

TripShield can call a free AI model running on your own laptop through Ollama (no account, no key). It's
**off by default**, because measuring it showed that a small model makes answers *less* accurate:

| Mode, on exam 3 (100 brand-new questions) | Fully right |
|---|---|
| Rule-based mode (default) | **72%** |
| qwen2.5:3b decides and answers | 52% |
| qwen2.5:3b rewrites the question, rules answer | 57–61% |
| qwen2.5:7b rewrites, rules answer (use rewrite only if clearly more confident) | 72% (no gain, 4–13 s per answer) |
| qwen2.5:7b rewrites, rules answer (prefer the rewrite) | 70% |

The 3-billion-parameter model paraphrases unfaithfully: it adds details that weren't asked, and turns
off-topic questions ("banana bread recipe") into insurance questions. Exact checks (delay versus plan,
policy IDs, flights, currency) never use the model in any mode.

The 7B model matched but did not beat the rules, and is 50–100 times slower. To experiment anyway (`TRIPSHIELD_AI_CHOICE=prefer` switches the strategy):

```bash
ollama pull qwen2.5:7b
```

Mac / Linux:

```bash
TRIPSHIELD_LLM=on OLLAMA_MODEL=qwen2.5:7b python3 tests/run_exam.py --exam heldout_questions_3.json
```

Windows (PowerShell):

```powershell
$env:TRIPSHIELD_LLM="on"; $env:OLLAMA_MODEL="qwen2.5:7b"; python tests/run_exam.py --exam heldout_questions_3.json
```

Without Ollama, or with it switched off, TripShield runs the rule-based mode with nothing to configure.

## How TripShield learns and how accurate it is

**Learning from data.** `data/knowledge_bank.json` is the chatbot's training data:
- for each of the 29 policy sections: a short, precise answer written in the policy's own words, plus many
  example questions (about 300 in total) showing how customers ask
- general intents: coverage overview, exclusions overview, plans, small talk
- out-of-scope examples: questions it must decline
- `strong_phrases`: wording that points clearly to one section (e.g. "diverted" -> 2.5)

`tripshield/matcher.py` learns from it with no extra packages:
1. **Spelling correction** against the vocabulary of the documents ("cancled" -> cancelled, "premuim" -> premium),
   never changing real English words, numbers or IDs.
2. **Matching** on character 3-grams (robust to typos) and words (robust to word order), TF-IDF weighted.
3. **Combining** that with the document search and the strong phrases. It declines when the wording doesn't
   resemble any known way of asking.

To teach it a new way of asking, add an example to `knowledge_bank.json` and restart. Questions with two
parts ("is X covered and how long does Y take?") get both answers.

**Measured accuracy.** Exams of realistic customer questions were written by separate agents that read only
the policy documents and data, never the code. They include typos, texting style, stories, off-topic questions
and edge cases.

| Exam | Questions | Old version | Current version |
|---|---|---|---|
| Exam 1 (used for tuning) | 160 | 62% | 99% |
| Exam 2: fresh, scored before tuning | 120 | 45% | **73%** before tuning, 98% after |
| Exam 3: fresh, final check (graded before tuning) | 100 | 35% | **70%** (72% after two small fixes) |

"Fully right" = the right kind of answer AND every key fact present. On genuinely new questions the
current version gets about 70-75% fully right, double the old version. Questions with unusual synonyms
("voided policy", "scrapped flight") or long formal emails are the main remaining misses; a language model
(Azure OpenAI, or a free local model) closes most of that gap. Run them yourself:

```bash
python3 tests/run_exam.py
python3 tests/run_exam.py --exam heldout_questions_2.json
```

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
