# Databricks notebook source
# MAGIC %md
# MAGIC # 05 · Silver: policies (incremental MERGE)
# MAGIC Reads **only the new rows** in `bronze.policies` (Delta streaming source + checkpoint), cleans
# MAGIC them and MERGEs them into `silver.policies` on `policy_id`. Batch 1 is never reloaded: when
# MAGIC batch 2 lands, only its 3,049 rows are processed.
# MAGIC
# MAGIC | Problem in the raw data | Fix in Silver |
# MAGIC |---|---|
# MAGIC | 160 duplicate rows (some with differently formatted dates) | keep one row per `policy_id` (latest ingested) |
# MAGIC | 3 date formats: `2015-01-05`, `05-01-2015`, `01/05/2015` | parsed by pattern into a real DATE |
# MAGIC | blank `status` (84) | `UNKNOWN` (never eligible) |
# MAGIC | blank `currency` (120) | payout currency defaults to USD (policy doc §3.4); premium INR left empty |
# MAGIC | blank `premium` (164) | kept empty here; imputed with the plan median in Gold, and counted in the DQ scorecard |
# MAGIC | blank `customer_id` (40) | `UNKNOWN` |
# MAGIC | premiums in USD / EUR / INR | `premium_inr` at the purchase-date rate |

# COMMAND ----------

# MAGIC %run ./00_config

# COMMAND ----------

from delta.tables import DeltaTable
from pyspark.sql import Window
from pyspark.sql import functions as F

TARGET = f"{SILVER}.policies"
LOG = f"{SILVER}.policies_load_log"


def blank_to_null(c):
    return F.when(F.trim(F.col(c)) == "", None).otherwise(F.trim(F.col(c)))


def parse_date(c):
    s = F.trim(F.col(c))
    return (F.when(s.rlike(r"^\d{4}-\d{2}-\d{2}$"), F.to_date(s, "yyyy-MM-dd"))
             .when(s.rlike(r"^\d{2}-\d{2}-\d{4}$"), F.to_date(s, "dd-MM-yyyy"))
             .when(s.rlike(r"^\d{2}/\d{2}/\d{4}$"), F.to_date(s, "MM/dd/yyyy")))


def clean(df, session):
    rates = session.table(f"{SILVER}.exchange_rates")
    lo, hi = rates.agg(F.min("rate_date"), F.max("rate_date")).first()
    latest = Window.partitionBy("policy_id").orderBy(F.col("_ingested_at").desc(), F.col("_source_file").desc())
    out = (df
        .select(blank_to_null("policy_id").alias("policy_id"),
                blank_to_null("customer_id").alias("customer_id"),
                blank_to_null("flight_key").alias("flight_key"),
                F.upper(blank_to_null("plan_id")).alias("plan_id"),
                parse_date("purchase_date").alias("purchase_date"),
                parse_date("travel_date").alias("travel_date"),
                F.expr("try_cast(nullif(trim(premium), '') AS DOUBLE)").alias("premium"),
                F.upper(blank_to_null("currency")).alias("currency"),
                F.upper(blank_to_null("status")).alias("status"),
                "_source_file", "_ingested_at")
        .where("policy_id IS NOT NULL")
        .withColumn("_rn", F.row_number().over(latest)).where("_rn = 1").drop("_rn")   # de-duplicate
        .withColumn("customer_id", F.coalesce("customer_id", F.lit("UNKNOWN")))
        .withColumn("status", F.coalesce("status", F.lit("UNKNOWN")))
        .withColumn("payout_currency", F.coalesce("currency", F.lit("USD")))
        # rate on the purchase date, clamped to the range of the rate table
        .withColumn("_rate_date", F.least(F.greatest("purchase_date", F.lit(lo)), F.lit(hi))))
    out = (out.join(rates.withColumnRenamed("rate_date", "_rate_date"), ["_rate_date", "currency"], "left")
              .withColumn("premium_inr", F.col("premium") * F.col("rate_to_inr"))
              .drop("_rate_date", "rate_to_inr")
              .withColumn("is_bought_after_flight", F.col("purchase_date") > F.col("travel_date"))
              .withColumn("_updated_at", F.current_timestamp()))
    return out.select("policy_id", "customer_id", "flight_key", "plan_id", "purchase_date", "travel_date",
                      "premium", "currency", "payout_currency", "premium_inr", "status",
                      "is_bought_after_flight", "_source_file", "_ingested_at", "_updated_at")


def upsert(batch_df, batch_id):
    session = batch_df.sparkSession
    raw_rows = batch_df.count()
    if raw_rows == 0:
        return
    cleaned = clean(batch_df, session)
    if not session.catalog.tableExists(TARGET):
        cleaned.limit(0).write.saveAsTable(TARGET)
    existing = session.table(TARGET).select("policy_id")
    updates = cleaned.join(existing, "policy_id", "left_semi").count()
    unique_rows = cleaned.count()
    (DeltaTable.forName(session, TARGET).alias("t")
        .merge(cleaned.alias("s"), "t.policy_id = s.policy_id")
        .whenMatchedUpdateAll()
        .whenNotMatchedInsertAll()
        .execute())
    files = ", ".join(sorted({r[0].split("/")[-1] for r in batch_df.select("_source_file").distinct().collect()}))
    (session.createDataFrame([(batch_id, files, raw_rows, raw_rows - unique_rows, unique_rows - updates, updates)],
                             "batch_id long, files string, raw_rows long, duplicates_removed long, "
                             "inserted long, updated long")
        .withColumn("loaded_at", F.current_timestamp())
        .write.mode("append").saveAsTable(LOG))


query = (spark.readStream.table(f"{BRONZE}.policies")
         .writeStream.foreachBatch(upsert)
         .option("checkpointLocation", f"{CHECKPOINTS}/silver_policies")
         .trigger(availableNow=True)
         .start())
query.awaitTermination()

# COMMAND ----------

# MAGIC %md ### Load history: batch 1 then batch 2, each processed once

# COMMAND ----------

if spark.catalog.tableExists(LOG):
    display(spark.table(LOG).orderBy("loaded_at"))
display(spark.sql(f"SELECT count(*) AS policies, count(DISTINCT policy_id) AS unique_ids, "
                  f"sum(CAST(is_bought_after_flight AS INT)) AS bought_after_flight FROM {TARGET}"))
