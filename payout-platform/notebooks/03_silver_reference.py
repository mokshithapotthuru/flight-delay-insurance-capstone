# Databricks notebook source
# MAGIC %md
# MAGIC # 03 · Silver: flights, airlines and exchange rates
# MAGIC - **Flights**: typed columns, `flight_date` from YEAR/MONTH/DAY, times like `5` → `00:05`,
# MAGIC   the `flight_key` (airline + flight number + date + origin) that links policies to flights,
# MAGIC   airline name from the airline reference file.
# MAGIC - **Exchange rates**: one rate per currency per day, to INR.

# COMMAND ----------

# MAGIC %run ./00_config

# COMMAND ----------

from pyspark.sql import Window
from pyspark.sql import functions as F

num = lambda c: F.expr(f"try_cast(nullif(trim({c}), '') AS DOUBLE)")
hhmm = lambda c: F.when(num(c).isNotNull(),
                        F.concat_ws(":", F.lpad((num(c).cast("int") / 100).cast("int").cast("string"), 2, "0"),
                                    F.lpad((num(c).cast("int") % 100).cast("string"), 2, "0")))

airlines = (spark.table(f"{BRONZE}.airlines")
            .select(F.trim("IATA_CODE").alias("airline_code"), F.trim("AIRLINE").alias("airline_name"))
            .dropDuplicates(["airline_code"]))
airlines.write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(f"{SILVER}.airlines")

f = spark.table(f"{BRONZE}.flights")
flights = (f
    .withColumn("flight_date", F.make_date(num("YEAR").cast("int"), num("MONTH").cast("int"), num("DAY").cast("int")))
    .withColumn("airline_code", F.trim("AIRLINE"))
    .withColumn("flight_number", num("FLIGHT_NUMBER").cast("int"))
    .withColumn("origin", F.trim("ORIGIN_AIRPORT"))
    .withColumn("destination", F.trim("DESTINATION_AIRPORT"))
    .withColumn("flight_key", F.concat_ws("_", "airline_code", F.col("flight_number").cast("string"),
                                          F.date_format("flight_date", "yyyyMMdd"), "origin"))
    .withColumn("cancelled", num("CANCELLED") == 1)
    .withColumn("diverted", num("DIVERTED") == 1)
    .withColumn("departure_delay", F.when(~F.col("cancelled"), num("DEPARTURE_DELAY")))   # cancelled: no delay value
    .withColumn("arrival_delay", F.when(~F.col("cancelled"), num("ARRIVAL_DELAY")))
    .withColumn("cancellation_reason", F.expr("nullif(trim(CANCELLATION_REASON), '')"))
    .withColumn("cancellation_reason_desc", F.expr(
        "CASE cancellation_reason WHEN 'A' THEN 'Airline' WHEN 'B' THEN 'Weather' "
        "WHEN 'C' THEN 'National air system' WHEN 'D' THEN 'Security' END"))
    .withColumn("scheduled_departure", hhmm("SCHEDULED_DEPARTURE"))
    .withColumn("scheduled_arrival", hhmm("SCHEDULED_ARRIVAL"))
    .withColumn("delay_bucket", F.expr(
        "CASE WHEN cancelled THEN 'Cancelled' WHEN departure_delay >= 180 THEN '3h+' "
        "WHEN departure_delay >= 120 THEN '2-3h' WHEN departure_delay >= 15 THEN '15m-2h' ELSE 'On time' END"))
    .withColumn("_rn", F.row_number().over(Window.partitionBy("flight_key").orderBy(F.col("_ingested_at").desc())))
    .where("_rn = 1")
    .join(airlines, "airline_code", "left")
    .withColumn("route", F.concat_ws("-", "origin", "destination"))
    .select("flight_key", "flight_date", "airline_code", "airline_name", "flight_number", "origin", "destination",
            "route", "scheduled_departure", "scheduled_arrival", "departure_delay", "arrival_delay", "cancelled",
            "cancellation_reason", "cancellation_reason_desc", "diverted", "delay_bucket"))
flights.write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(f"{SILVER}.flights")

rates = (spark.table(f"{BRONZE}.exchange_rates")
         .select(F.to_date(F.trim("rate_date")).alias("rate_date"), F.upper(F.trim("currency")).alias("currency"),
                 num("rate_to_inr").alias("rate_to_inr"), "_ingested_at")
         .withColumn("_rn", F.row_number().over(Window.partitionBy("rate_date", "currency").orderBy(F.col("_ingested_at").desc())))
         .where("_rn = 1 AND rate_date IS NOT NULL").drop("_rn", "_ingested_at"))
rates.write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(f"{SILVER}.exchange_rates")

# COMMAND ----------

display(spark.sql(f"""
  SELECT 'silver.flights' AS table_name, count(*) AS rows FROM {SILVER}.flights
  UNION ALL SELECT 'silver.airlines', count(*) FROM {SILVER}.airlines
  UNION ALL SELECT 'silver.exchange_rates', count(*) FROM {SILVER}.exchange_rates"""))
display(spark.sql(f"SELECT delay_bucket, count(*) flights FROM {SILVER}.flights GROUP BY 1 ORDER BY 2 DESC"))
