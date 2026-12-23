# Databricks notebook source
# MAGIC %md
# MAGIC # 06 · Silver: payouts
# MAGIC Payments are typed and cleaned but **not** de-duplicated: a policy paid twice is a business
# MAGIC problem that Gold must report, so every payment row is kept and numbered per policy
# MAGIC (`payment_seq`). Until `payouts.csv` lands (incremental step), an empty table is created so
# MAGIC Gold can still run.

# COMMAND ----------

# MAGIC %run ./00_config

# COMMAND ----------

from pyspark.sql import Window
from pyspark.sql import functions as F

TARGET = f"{SILVER}.payouts"
SCHEMA = ("payout_id STRING, policy_id STRING, payout_amount DOUBLE, currency STRING, paid_date DATE, "
          "payout_status STRING, payment_seq INT, is_repeat_payment BOOLEAN")

if not spark.catalog.tableExists(f"{BRONZE}.payouts"):
    spark.createDataFrame([], SCHEMA).write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(TARGET)
    print("No payouts landed yet: created an empty silver.payouts.")
else:
    s = lambda c: F.when(F.trim(F.col(c)) == "", None).otherwise(F.trim(F.col(c)))
    seq = Window.partitionBy("policy_id").orderBy("paid_date", "payout_id")
    payouts = (spark.table(f"{BRONZE}.payouts")
        .select(s("payout_id").alias("payout_id"), s("policy_id").alias("policy_id"),
                F.expr("try_cast(nullif(trim(payout_amount), '') AS DOUBLE)").alias("payout_amount"),
                F.upper(s("currency")).alias("currency"),
                F.to_date(s("paid_date")).alias("paid_date"),
                F.upper(s("payout_status")).alias("payout_status"), "_ingested_at")
        .withColumn("_rn", F.row_number().over(Window.partitionBy("payout_id").orderBy(F.col("_ingested_at").desc())))
        .where("_rn = 1 AND payout_id IS NOT NULL")          # same payout_id loaded twice = load duplicate, drop it
        .withColumn("payment_seq", F.row_number().over(seq))   # same policy paid twice = business issue, keep it
        .withColumn("is_repeat_payment", F.col("payment_seq") > 1)
        .drop("_rn", "_ingested_at"))
    payouts.write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(TARGET)

display(spark.sql(f"SELECT count(*) AS payments, count(DISTINCT policy_id) AS policies_paid, "
                  f"sum(CAST(is_repeat_payment AS INT)) AS repeat_payments FROM {TARGET}"))
