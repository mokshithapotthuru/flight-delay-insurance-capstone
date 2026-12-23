# Databricks notebook source
# MAGIC %md
# MAGIC # TripShield on Azure Databricks: RAG with Vector Search + Model Serving
# MAGIC
# MAGIC Same design as the local app, using Databricks services:
# MAGIC 1. Policy documents (Markdown) in a Unity Catalog Volume
# MAGIC 2. Split into sections -> Delta table `policy_chunks`
# MAGIC 3. **Databricks Vector Search** index (managed embeddings, `databricks-gte-large-en`)
# MAGIC 4. Retrieve top sections -> **Foundation Model API** chat model writes the answer from them only
# MAGIC 5. Optional: policy ID lookup in `gold.payout_eligibility` (from the data project)
# MAGIC
# MAGIC **Status:** written for Azure Databricks with Unity Catalog. It has not been run yet; it needs
# MAGIC workspace access with Vector Search and Model Serving enabled. Adjust the names in the config cell.

# COMMAND ----------

# MAGIC %pip install -q databricks-vectorsearch mlflow
# MAGIC %restart_python

# COMMAND ----------

CATALOG = "flight_insurance"          # Unity Catalog catalog
SCHEMA = "tripshield"                 # schema for the AI project
DOCS_PATH = f"/Volumes/{CATALOG}/{SCHEMA}/docs"   # upload docs/*.md here
GOLD_TABLE = f"{CATALOG}.gold.payout_eligibility"  # from the data project
VS_ENDPOINT = "tripshield-vs"
EMBED_MODEL = "databricks-gte-large-en"
CHAT_MODEL = "databricks-meta-llama-3-3-70b-instruct"  # or an Azure OpenAI external model endpoint
CHUNK_TABLE = f"{CATALOG}.{SCHEMA}.policy_chunks"
INDEX_NAME = f"{CATALOG}.{SCHEMA}.policy_chunks_index"

spark.sql(f"CREATE SCHEMA IF NOT EXISTS {CATALOG}.{SCHEMA}")
spark.sql(f"CREATE VOLUME IF NOT EXISTS {CATALOG}.{SCHEMA}.docs")

# COMMAND ----------

# MAGIC %md ## 1-2. Load the documents and split them into sections

# COMMAND ----------

import os, re

rows = []
for fname in sorted(os.listdir(DOCS_PATH)):
    if not fname.endswith(".md"):
        continue
    title, section, lines = fname, None, []
    text = open(os.path.join(DOCS_PATH, fname), encoding="utf-8").read().splitlines() + ["## END"]
    for line in text:
        if line.startswith("# "):
            title = line[2:].strip()
        elif line.startswith("## "):
            if section:
                body = "\n".join(l for l in lines if l.strip())
                rows.append((f"{fname[:-3]}#{section.split()[0]}", title, section,
                             f"{title} - {section}\n{body}"))
            section, lines = line[3:].strip(), []
        elif section:
            lines.append(line)

df = spark.createDataFrame(rows, "chunk_id string, doc_title string, section string, content string")
df.write.mode("overwrite").option("delta.enableChangeDataFeed", "true").saveAsTable(CHUNK_TABLE)
display(spark.table(CHUNK_TABLE))

# COMMAND ----------

# MAGIC %md ## 3. Create the Vector Search endpoint and index (search by meaning)

# COMMAND ----------

from databricks.vector_search.client import VectorSearchClient

vsc = VectorSearchClient()
if VS_ENDPOINT not in [e["name"] for e in vsc.list_endpoints().get("endpoints", [])]:
    vsc.create_endpoint_and_wait(name=VS_ENDPOINT, endpoint_type="STANDARD")

try:
    index = vsc.get_index(VS_ENDPOINT, INDEX_NAME)
    index.sync()
except Exception:
    index = vsc.create_delta_sync_index_and_wait(
        endpoint_name=VS_ENDPOINT,
        index_name=INDEX_NAME,
        source_table_name=CHUNK_TABLE,
        pipeline_type="TRIGGERED",
        primary_key="chunk_id",
        embedding_source_column="content",
        embedding_model_endpoint_name=EMBED_MODEL,
    )

# COMMAND ----------

# MAGIC %md ## 4. Retrieve + generate

# COMMAND ----------

import mlflow.deployments

llm = mlflow.deployments.get_deploy_client("databricks")
NOT_FOUND = ("I'm sorry, our policy documents do not contain the answer to that question, "
             "so I won't guess. Please contact customer support for help.")
SYSTEM_PROMPT = f"""You are TripShield, a travel insurance assistant for flight delay cover.
- Answer ONLY from the numbered context sections. Do not use outside knowledge.
- Write 2-5 short, customer-friendly sentences.
- End with "Source:" and the section citation(s) you used.
- If the context does not answer the question, reply exactly: "{NOT_FOUND}"
- You explain rules only. Never say a claim is approved; the payout platform decides.
- Flight data is historical (January 2015). Never give live or future flight status."""


def retrieve(question, k=3):
    res = index.similarity_search(query_text=question, columns=["chunk_id", "doc_title", "section", "content"],
                                  num_results=k)
    cols = [c["name"] for c in res["manifest"]["columns"]]
    return [dict(zip(cols, r)) for r in res["result"]["data_array"]]


def policy_context(question):
    m = re.search(r"\bPOL\s?-?(\d{1,5})\b", question, re.I)
    if not m:
        return ""
    pid = f"POL{int(m.group(1)):05d}"
    rows = spark.table(GOLD_TABLE).where(f"policy_id = '{pid}'").limit(1).toPandas()
    if rows.empty:
        return f"[Gold] No record found for policy {pid}."
    return "[Gold payout table] " + rows.iloc[0].to_json()


def ask(question):
    hits = retrieve(question)
    context = "\n\n".join(f"[{i}] {h['doc_title']}, section {h['section']}\n{h['content']}"
                          for i, h in enumerate(hits, 1))
    extra = policy_context(question)
    if extra:
        context += f"\n\n{extra}"
    out = llm.predict(endpoint=CHAT_MODEL, inputs={
        "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                     {"role": "user", "content": f"Context:\n{context}\n\nQuestion: {question}"}],
        "temperature": 0, "max_tokens": 400})
    return out["choices"][0]["message"]["content"], [f"{h['doc_title']} §{h['section']}" for h in hits]

# COMMAND ----------

# MAGIC %md ## 5. Chat (type a question in the widget)

# COMMAND ----------

dbutils.widgets.text("question", "My flight was 4 hours late. Do I get paid?", "Ask TripShield")
answer, sources = ask(dbutils.widgets.get("question"))
print(answer, "\n\nRetrieved:", sources)

# COMMAND ----------

# MAGIC %md ## 6. Evaluate on the test questions (upload tests/test_questions.json to the Volume)

# COMMAND ----------

import json, pandas as pd

cases = json.load(open(f"{DOCS_PATH}/test_questions.json"))
results = []
for c in cases:
    a, s = ask(c["question"])
    declined = NOT_FOUND[:40] in a
    results.append({"id": c["id"], "category": c["category"], "question": c["question"],
                    "answer": a, "declined": declined, "should_decline": c.get("declined", False),
                    "decline_ok": declined == c.get("declined", False)})
res = pd.DataFrame(results)
display(res)
print(f"Decline behaviour correct: {res.decline_ok.sum()}/{len(res)}")
