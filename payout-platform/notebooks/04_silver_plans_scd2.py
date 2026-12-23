# Databricks notebook source
# MAGIC %md
# MAGIC # 04 · Silver: plan history (SCD Type 2)
# MAGIC Keeps **every version** of every plan with `valid_from`, `valid_to` and `is_current`, so each
# MAGIC policy is judged by the rule in force on its **purchase date**.
# MAGIC
# MAGIC | plan | version | threshold | valid |
# MAGIC |---|---|---|---|
# MAGIC | STANDARD | 1 | 180 min | 2014-12-01 → 2015-01-09 |
# MAGIC | STANDARD | 2 | 120 min | 2015-01-10 → 9999-12-31 (current) |
# MAGIC
# MAGIC The MERGE closes the old version and inserts the new one. It is idempotent: re-running it, or
# MAGIC re-reading an older file, changes nothing.

# COMMAND ----------

# MAGIC %run ./00_config

# COMMAND ----------

from pyspark.sql import functions as F

TARGET = f"{SILVER}.plans_history"
spark.sql(f"""
  CREATE TABLE IF NOT EXISTS {TARGET} (
    plan_id STRING, plan_name STRING, threshold_minutes INT, payout_amount_usd DOUBLE,
    valid_from DATE, valid_to DATE, is_current BOOLEAN, row_hash STRING, _loaded_at TIMESTAMP)
  COMMENT 'Plan rules, SCD Type 2'""")

incoming = (spark.table(f"{BRONZE}.plans")
            .select(F.trim("plan_id").alias("plan_id"), F.upper(F.trim("plan_name")).alias("plan_name"),
                    F.expr("try_cast(threshold_minutes AS INT)").alias("threshold_minutes"),
                    F.expr("try_cast(payout_amount_usd AS DOUBLE)").alias("payout_amount_usd"),
                    F.to_date(F.trim("last_updated")).alias("valid_from"))
            .dropDuplicates()
            .withColumn("row_hash", F.sha2(F.concat_ws("|", "plan_name", "threshold_minutes", "payout_amount_usd"), 256)))

# Apply versions in date order, so both files arriving in one run still build the right history.
for (vf,) in incoming.select("valid_from").distinct().orderBy("valid_from").collect():
    incoming.where(F.col("valid_from") == F.lit(vf)).createOrReplaceTempView("plans_staged")
    spark.sql(f"""
      MERGE INTO {TARGET} t
      USING (
        -- rows newer than the plan's latest version only (keeps the MERGE idempotent)
        WITH s AS (
          SELECT s.* FROM plans_staged s
          LEFT JOIN (SELECT plan_id, max(valid_from) AS max_from FROM {TARGET} GROUP BY plan_id) m USING (plan_id)
          WHERE m.max_from IS NULL OR s.valid_from > m.max_from)
        SELECT s.plan_id AS merge_key, s.* FROM s
        UNION ALL
        -- changed plans: a second copy with no key, so it is INSERTED as the new version
        SELECT NULL AS merge_key, s.* FROM s
        JOIN {TARGET} t ON t.plan_id = s.plan_id AND t.is_current AND t.row_hash <> s.row_hash
      ) src
      ON t.plan_id = src.merge_key AND t.is_current
      WHEN MATCHED AND t.row_hash <> src.row_hash THEN
        UPDATE SET t.is_current = false, t.valid_to = date_sub(src.valid_from, 1)
      WHEN NOT MATCHED THEN
        INSERT (plan_id, plan_name, threshold_minutes, payout_amount_usd, valid_from, valid_to, is_current, row_hash, _loaded_at)
        VALUES (src.plan_id, src.plan_name, src.threshold_minutes, src.payout_amount_usd, src.valid_from,
                DATE'9999-12-31', true, src.row_hash, current_timestamp())
    """)

# COMMAND ----------

display(spark.sql(f"SELECT plan_id, plan_name, threshold_minutes, payout_amount_usd, valid_from, valid_to, is_current "
                  f"FROM {TARGET} ORDER BY plan_id, valid_from"))
