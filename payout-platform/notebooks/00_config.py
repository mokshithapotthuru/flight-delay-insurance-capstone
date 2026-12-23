# Databricks notebook source
# MAGIC %md
# MAGIC # 00 · Config (shared)
# MAGIC Included by every other notebook with `%run ./00_config`. Change names here only.
# MAGIC
# MAGIC | Setting | Default | Meaning |
# MAGIC |---|---|---|
# MAGIC | `catalog` | `flight_insurance` | Unity Catalog catalog. If you can't create catalogs, set it to your workspace catalog (often the workspace name). |

# COMMAND ----------

dbutils.widgets.text("catalog", "flight_insurance", "Unity Catalog catalog")
CATALOG = dbutils.widgets.get("catalog").strip()
Q_CATALOG = f"`{CATALOG}`"      # quoted, so names with hyphens work in SQL

BRONZE = f"{Q_CATALOG}.bronze"
SILVER = f"{Q_CATALOG}.silver"
GOLD = f"{Q_CATALOG}.gold"

# Raw files land here (Unity Catalog volume). Auto Loader watches one folder per source.
LANDING = f"/Volumes/{CATALOG}/bronze/landing"
CHECKPOINTS = f"/Volumes/{CATALOG}/bronze/checkpoints"
META = f"{LANDING}/_meta"          # expected_results.json (not read by Auto Loader)

SOURCES = ["flights", "airlines", "exchange_rates", "plans", "policies", "payouts"]

# Which files belong to each load step (see 01_setup)
INITIAL_FILES = {
    "flights": ["flights.csv"],
    "airlines": ["airlines.csv"],
    "exchange_rates": ["exchange_rates.csv"],
    "plans": ["plans_batch1.csv"],
    "policies": ["policies_batch1.csv"],
}
INCREMENTAL_FILES = {
    "plans": ["plans_batch2.csv"],          # SCD Type 2 change: STANDARD 180 -> 120 min
    "policies": ["policies_batch2.csv"],    # later purchases, merged without reloading batch 1
    "payouts": ["payouts.csv"],             # payments made after the flights
}

print(f"catalog={CATALOG}  landing={LANDING}")
