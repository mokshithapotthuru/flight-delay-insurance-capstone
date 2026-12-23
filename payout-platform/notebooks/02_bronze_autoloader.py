# Databricks notebook source
# MAGIC %md
# MAGIC # 02 · Bronze: raw load with Auto Loader
# MAGIC Every CSV is loaded **as it is**: all columns kept as strings, nothing cleaned, plus two audit
# MAGIC columns (`_source_file`, `_ingested_at`). Auto Loader remembers which files it has already read
# MAGIC (checkpoint), so running this again only picks up **new** files: that is what makes the
# MAGIC policies batch 2 load incremental.

# COMMAND ----------

# MAGIC %run ./00_config

# COMMAND ----------

import os
from pyspark.sql import functions as F


def ingest(source: str):
    folder = f"{LANDING}/{source}"
    if not any(f.endswith(".csv") for f in os.listdir(folder)):
        print(f"{source:<15} no files yet, skipped")
        return None
    stream = (spark.readStream.format("cloudFiles")
              .option("cloudFiles.format", "csv")
              .option("header", "true")
              .option("cloudFiles.inferColumnTypes", "false")          # raw = strings
              .option("cloudFiles.schemaLocation", f"{CHECKPOINTS}/bronze_{source}/schema")
              .option("cloudFiles.schemaEvolutionMode", "addNewColumns")
              .load(folder)
              .withColumn("_source_file", F.col("_metadata.file_path"))
              .withColumn("_ingested_at", F.current_timestamp()))
    return (stream.writeStream
            .option("checkpointLocation", f"{CHECKPOINTS}/bronze_{source}/checkpoint")
            .option("mergeSchema", "true")
            .trigger(availableNow=True)
            .toTable(f"{BRONZE}.{source}"))


queries = {s: ingest(s) for s in SOURCES}
for s, q in queries.items():
    if q is not None:
        q.awaitTermination()

# COMMAND ----------

rows = []
for s in SOURCES:
    if spark.catalog.tableExists(f"{BRONZE}.{s}"):
        t = spark.table(f"{BRONZE}.{s}")
        rows.append((s, t.count(), t.select("_source_file").distinct().count()))
display(spark.createDataFrame(rows, "bronze_table string, rows long, files_loaded long"))
