# Databricks notebook source
# MAGIC %md
# MAGIC # 08 · Validation
# MAGIC Checks the pipeline output against `expected_results.json` (written by the data generator) and
# MAGIC basic rules that must always hold. The notebook **fails** if a check fails, so the Fabric
# MAGIC pipeline run shows red instead of silently publishing wrong numbers.
# MAGIC
# MAGIC After the **initial** load only batch-1 checks apply; the full set applies after the
# MAGIC **incremental** load (policies batch 2, plans batch 2, payouts).

# COMMAND ----------

# MAGIC %run ./00_config

# COMMAND ----------

import json
import os

one = lambda q: spark.sql(q).first()[0]
exp_path = f"{META}/expected_results.json"
exp = json.load(open(exp_path)) if os.path.exists(exp_path) else None
payouts_loaded = one(f"SELECT count(*) FROM {SILVER}.payouts") > 0
full = payouts_loaded and one(f"SELECT count(DISTINCT _source_file) FROM {BRONZE}.policies") >= 2

checks = []   # (check, actual, expected)
dq = {r.metric: r.value for r in spark.table(f"{GOLD}.data_quality_scorecard").collect()}

# rules that always hold
checks += [
    ("silver.policies has one row per policy_id",
     one(f"SELECT count(*) - count(DISTINCT policy_id) FROM {SILVER}.policies"), 0),
    ("every policy date parsed", dq["Dates that failed to parse"], 0),
    ("every policy has a plan version",
     one(f"SELECT count(*) FROM {GOLD}.payout_eligibility WHERE threshold_applied IS NULL"), 0),
    ("every policy matches a flight", dq["Policies with no flight record"], 0),
    ("gold row count = silver row count",
     one(f"SELECT count(*) FROM {GOLD}.payout_eligibility"), one(f"SELECT count(*) FROM {SILVER}.policies")),
]

if exp and full:
    recon = {r.recon_status: r.n for r in spark.sql(
        f"SELECT recon_status, count(*) AS n FROM {GOLD}.payout_eligibility GROUP BY 1").collect()}
    by_plan = {r.plan_id: r.n for r in spark.sql(
        f"SELECT plan_id, count(*) AS n FROM {GOLD}.payout_eligibility WHERE is_eligible GROUP BY 1").collect()}
    checks += [
        ("raw policy rows", dq["Raw policy rows"], exp["policies"]["raw_rows"]),
        ("unique policies", dq["Unique policies"], exp["policies"]["unique_policies"]),
        ("duplicate rows removed", dq["Duplicate rows removed"], exp["policies"]["duplicate_rows"]),
        ("missing premium", dq["Missing premium"], exp["nulls_unique_policies"]["premium"]),
        ("missing currency", dq["Missing currency"], exp["nulls_unique_policies"]["currency"]),
        ("missing status", dq["Missing status"], exp["nulls_unique_policies"]["status"]),
        ("missing customer_id", dq["Missing customer_id"], exp["nulls_unique_policies"]["customer_id"]),
        ("bought after the flight", dq["Bought after the flight"], exp["bought_after_flight"]),
        ("eligible policies", sum(by_plan.values()), exp["eligible_policies"]),
        *[(f"eligible {k}", by_plan.get(k, 0), v) for k, v in exp["eligible_by_plan"].items()],
        ("eligible but not paid", recon.get("ELIGIBLE_NOT_PAID", 0), exp["reconciliation"]["eligible_not_paid"]),
        ("paid but not eligible", recon.get("PAID_NOT_ELIGIBLE", 0), exp["reconciliation"]["paid_not_eligible"]),
        ("paid twice", recon.get("PAID_TWICE", 0), exp["reconciliation"]["paid_twice"]),
        ("plan versions (SCD2)", one(f"SELECT count(*) FROM {SILVER}.plans_history"), exp["scd2"]["plan_versions"]),
        ("payout rows", one(f"SELECT count(*) FROM {SILVER}.payouts"), exp["rows"]["payouts"]),
        ("flights", one(f"SELECT count(*) FROM {SILVER}.flights"), exp["rows"]["flights"]),
    ]
elif exp:
    checks += [
        ("batch 1 unique policies", one(f"SELECT count(*) FROM {SILVER}.policies"), exp["policies"]["unique_in_batch1"]),
        ("plan versions after batch 1", one(f"SELECT count(*) FROM {SILVER}.plans_history"), 3),
    ]

result = spark.createDataFrame([(c, int(a), int(e), int(a) == int(e)) for c, a, e in checks],
                               "check string, actual long, expected long, passed boolean")
display(result)
failed = [c for c, a, e in checks if int(a) != int(e)]
print(f"{len(checks) - len(failed)}/{len(checks)} checks passed ({'full load' if full else 'initial load'})")
if not exp:
    print("expected_results.json not found in the landing volume: only rule checks were run.")
if failed:
    raise AssertionError(f"Validation failed: {failed}")
