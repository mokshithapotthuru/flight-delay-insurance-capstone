# Databricks notebook source
# MAGIC %md
# MAGIC # 01 · Setup and file landing
# MAGIC Creates the catalog, the `bronze` / `silver` / `gold` schemas and the landing volume, then
# MAGIC copies the raw CSV files into the landing folders so Auto Loader can pick them up.
# MAGIC
# MAGIC **`load_step` widget**
# MAGIC - `initial`: flights, airlines, exchange rates, plans batch 1, policies batch 1
# MAGIC - `incremental`: plans batch 2 (SCD2 change), policies batch 2, payouts
# MAGIC - `none`: only create objects (use this if you upload files to the volume yourself)
# MAGIC
# MAGIC Files are read from the repo's `payout-platform/data/` folder when this notebook runs from a
# MAGIC Databricks Git folder. Otherwise set `data_path` to wherever you uploaded the CSVs.

# COMMAND ----------

# MAGIC %run ./00_config

# COMMAND ----------

import os
import shutil

dbutils.widgets.dropdown("load_step", "initial", ["initial", "incremental", "none"], "Files to land")
dbutils.widgets.text("data_path", "", "Folder with the CSVs (blank = repo data/)")
LOAD_STEP = dbutils.widgets.get("load_step")
DATA_PATH = dbutils.widgets.get("data_path").strip()

# COMMAND ----------

# Catalog: needs CREATE CATALOG permission. If it fails, set the `catalog` widget to an existing catalog.
try:
    spark.sql(f"CREATE CATALOG IF NOT EXISTS {Q_CATALOG}")
except Exception as e:
    print(f"Could not create catalog {CATALOG} ({str(e)[:160]}...). Using it if it already exists.")
spark.sql(f"USE CATALOG {Q_CATALOG}")
for schema, comment in [("bronze", "Raw files as they arrive"),
                        ("silver", "Cleaned, de-duplicated, converted to INR"),
                        ("gold", "Business-ready tables for Power BI and TripShield")]:
    spark.sql(f"CREATE SCHEMA IF NOT EXISTS {Q_CATALOG}.{schema} COMMENT '{comment}'")
spark.sql(f"CREATE VOLUME IF NOT EXISTS {Q_CATALOG}.bronze.landing COMMENT 'Raw CSV drop zone watched by Auto Loader'")
spark.sql(f"CREATE VOLUME IF NOT EXISTS {Q_CATALOG}.bronze.checkpoints COMMENT 'Auto Loader / streaming state'")
for s in SOURCES + ["_meta"]:
    os.makedirs(f"{LANDING}/{s}", exist_ok=True)
print("Objects ready.")

# COMMAND ----------

def repo_data_folder():
    """payout-platform/data next to this notebooks folder (works in a Git folder)."""
    # DBR 14+ / serverless: the working directory of a workspace notebook is its own folder
    candidate = os.path.normpath(os.path.join(os.getcwd(), "..", "data"))
    if os.path.isdir(candidate):
        return candidate
    nb = dbutils.notebook.entry_point.getDbutils().notebook().getContext().notebookPath().get()
    nb = nb if nb.startswith("/Workspace") else "/Workspace" + nb
    return os.path.join(os.path.dirname(os.path.dirname(nb)), "data")

src_dir = DATA_PATH or repo_data_folder()
plan = {"initial": INITIAL_FILES, "incremental": INCREMENTAL_FILES, "none": {}}[LOAD_STEP]
copied = []
for source, files in plan.items():
    for name in files:
        src, dst = os.path.join(src_dir, name), f"{LANDING}/{source}/{name}"
        if not os.path.exists(src):
            raise FileNotFoundError(f"{src} not found. Run from the Git folder, or set the data_path widget "
                                    "to the folder (or volume) that holds the CSV files.")
        if os.path.exists(dst):
            print(f"skip (already landed): {dst}")
            continue
        shutil.copyfile(src, dst)
        copied.append(dst)
meta_src = os.path.join(src_dir, "expected_results.json")
if LOAD_STEP != "none" and os.path.exists(meta_src):
    shutil.copyfile(meta_src, f"{META}/expected_results.json")

print(f"Landed {len(copied)} file(s) from {src_dir}:")
for c in copied:
    print("  ", c)

# COMMAND ----------

display(spark.createDataFrame(
    [(s, len([f for f in os.listdir(f"{LANDING}/{s}") if f.endswith(".csv")])) for s in SOURCES],
    "source string, files_in_landing int"))
