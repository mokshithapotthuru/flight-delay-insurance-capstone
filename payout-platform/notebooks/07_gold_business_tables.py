# Databricks notebook source
# MAGIC %md
# MAGIC # 07 · Gold: business tables (the 10 use cases)
# MAGIC
# MAGIC **Payout rule:** a policy qualifies when it is `ACTIVE`, was bought **before** the flight date, and
# MAGIC the flight was **cancelled** or delayed by **at least the threshold of the plan version in force on
# MAGIC the purchase date**. The payout is the plan's USD amount converted to the policy currency at the
# MAGIC flight-date rate.
# MAGIC
# MAGIC | # | Use case | Gold table |
# MAGIC |---|---|---|
# MAGIC | 1 | Payout eligibility | `payout_eligibility` |
# MAGIC | 2 | Delay hotspots | `delay_hotspots_airline`, `delay_hotspots_route` |
# MAGIC | 3 | Loss ratio by plan | `loss_ratio_by_plan` |
# MAGIC | 4 | Payout reconciliation | `payout_reconciliation` |
# MAGIC | 5 | Threshold scenario (3 h → 2 h) | `threshold_scenario` |
# MAGIC | 6 | Payout turnaround | `payout_turnaround` |
# MAGIC | 7 | Multi-currency reporting | `currency_summary` |
# MAGIC | 8 | Data quality scorecard | `data_quality_scorecard` |
# MAGIC | 9 | Plan history (SCD2) | `plan_history` |
# MAGIC | 10 | Last-minute buying | `last_minute_analysis` |

# COMMAND ----------

# MAGIC %run ./00_config

# COMMAND ----------

dbutils.widgets.text("scenario_threshold", "120", "Use case 5: delay limit to test (minutes)")
SCENARIO = int(dbutils.widgets.get("scenario_threshold"))

# Exchange rate for a date: clamp to the rate table range (rates cover 1 Dec 2014 - 31 Jan 2015)
spark.sql(f"""
  CREATE OR REPLACE TEMP VIEW rate_bounds AS
  SELECT min(rate_date) AS lo, max(rate_date) AS hi FROM {SILVER}.exchange_rates""")

def sql(q):
    return spark.sql(q)

# COMMAND ----------

# MAGIC %md ## 1 + 4 · Payout eligibility and reconciliation status (one row per policy)

# COMMAND ----------

sql(f"""
CREATE OR REPLACE TABLE {GOLD}.payout_eligibility
COMMENT 'One row per policy: eligibility, reason, amount due, payments recorded, reconciliation status'
AS
WITH pay AS (
  -- each payment converted at its own currency's rate on the flight date
  SELECT x.policy_id, count(*) AS payment_count, min(x.paid_date) AS first_paid_date,
         sum(x.payout_amount * r.rate_to_inr) AS paid_inr
  FROM {SILVER}.payouts x
  JOIN {SILVER}.policies p ON p.policy_id = x.policy_id
  CROSS JOIN rate_bounds b
  LEFT JOIN {SILVER}.exchange_rates r
    ON r.currency = x.currency AND r.rate_date = least(greatest(p.travel_date, b.lo), b.hi)
  GROUP BY x.policy_id),
base AS (
  SELECT p.policy_id, p.customer_id, p.flight_key, p.plan_id, p.purchase_date, p.travel_date, p.status,
         p.premium, p.currency, p.payout_currency, p.premium_inr, p.is_bought_after_flight,
         f.flight_date, f.airline_code, f.airline_name, f.route, f.departure_delay, f.cancelled,
         f.cancellation_reason_desc, f.delay_bucket,
         v.plan_name, v.threshold_minutes AS threshold_applied, v.payout_amount_usd, v.valid_from AS plan_version_from,
         least(greatest(p.travel_date, b.lo), b.hi) AS rate_date
  FROM {SILVER}.policies p
  CROSS JOIN rate_bounds b
  LEFT JOIN {SILVER}.flights f ON p.flight_key = f.flight_key
  LEFT JOIN {SILVER}.plans_history v
    ON p.plan_id = v.plan_id AND p.purchase_date BETWEEN v.valid_from AND v.valid_to),
judged AS (
  SELECT *,
    coalesce(flight_date IS NOT NULL AND status = 'ACTIVE' AND purchase_date < travel_date
             AND (cancelled OR departure_delay >= threshold_applied), false) AS is_eligible,
    CASE WHEN flight_date IS NULL THEN 'No matching flight record'
         WHEN threshold_applied IS NULL THEN 'No plan version for purchase date'
         WHEN status <> 'ACTIVE' THEN concat('Policy status is ', status)
         WHEN NOT purchase_date < travel_date THEN 'Bought on or after the flight date'
         WHEN cancelled THEN 'Flight cancelled'
         WHEN departure_delay >= threshold_applied
           THEN concat('Delay ', CAST(departure_delay AS INT), ' min >= plan limit ', threshold_applied, ' min')
         ELSE concat('Delay ', coalesce(CAST(departure_delay AS INT), 0), ' min < plan limit ', threshold_applied, ' min')
    END AS reason
  FROM base)
SELECT j.policy_id, j.customer_id, j.flight_key, j.airline_code, j.airline_name, j.route, j.plan_id, j.plan_name,
       j.plan_version_from, j.threshold_applied, j.purchase_date, j.travel_date, j.status, j.departure_delay,
       j.cancelled, j.cancellation_reason_desc, j.delay_bucket, j.is_eligible, j.reason,
       CASE WHEN j.is_eligible THEN j.payout_amount_usd ELSE 0 END                        AS payout_due_usd,
       j.payout_currency,
       round(CASE WHEN j.is_eligible THEN j.payout_amount_usd * usd.rate_to_inr / loc.rate_to_inr ELSE 0 END, 2)
                                                                                          AS payout_due_local,
       round(CASE WHEN j.is_eligible THEN j.payout_amount_usd * usd.rate_to_inr ELSE 0 END, 2) AS payout_due_inr,
       coalesce(pay.payment_count, 0)                                                     AS payment_count,
       pay.first_paid_date,
       coalesce(pay.paid_inr, 0)                                                          AS paid_inr,
       CASE WHEN j.is_eligible AND pay.payment_count > 1 THEN 'PAID_TWICE'
            WHEN j.is_eligible AND pay.payment_count = 1 THEN 'PAID'
            WHEN j.is_eligible THEN 'ELIGIBLE_NOT_PAID'
            WHEN pay.payment_count >= 1 THEN 'PAID_NOT_ELIGIBLE'
            ELSE 'NOT_ELIGIBLE' END                                                       AS recon_status,
       datediff(j.travel_date, j.purchase_date)                                           AS lead_days,
       CASE WHEN datediff(j.travel_date, j.purchase_date) < 0 THEN 'Bought after flight'
            WHEN datediff(j.travel_date, j.purchase_date) <= 3 THEN '0-3 days'
            WHEN datediff(j.travel_date, j.purchase_date) <= 14 THEN '4-14 days'
            ELSE '15+ days' END                                                           AS lead_bucket,
       datediff(pay.first_paid_date, j.travel_date)                                       AS turnaround_days,
       j.premium, j.currency, j.premium_inr
FROM judged j
LEFT JOIN pay ON pay.policy_id = j.policy_id
LEFT JOIN {SILVER}.exchange_rates usd  ON usd.rate_date = j.rate_date AND usd.currency = 'USD'
LEFT JOIN {SILVER}.exchange_rates loc  ON loc.rate_date = j.rate_date AND loc.currency = j.payout_currency
""")

sql(f"""
CREATE OR REPLACE TABLE {GOLD}.payout_reconciliation
COMMENT 'Use case 4: policies to pay, payments to recover, double payments'
AS
SELECT policy_id, plan_name, travel_date, recon_status, reason, payment_count, first_paid_date,
       payout_due_inr, paid_inr,
       CASE recon_status WHEN 'ELIGIBLE_NOT_PAID' THEN payout_due_inr ELSE 0 END          AS amount_to_pay_inr,
       CASE recon_status WHEN 'PAID_NOT_ELIGIBLE' THEN paid_inr
                         WHEN 'PAID_TWICE' THEN round(paid_inr - payout_due_inr, 2) ELSE 0 END AS amount_to_recover_inr,
       CASE recon_status WHEN 'ELIGIBLE_NOT_PAID' THEN 'Pay the customer'
                         WHEN 'PAID_NOT_ELIGIBLE' THEN 'Review and recover payment'
                         WHEN 'PAID_TWICE' THEN 'Recover the duplicate payment' END       AS action
FROM {GOLD}.payout_eligibility
WHERE recon_status IN ('ELIGIBLE_NOT_PAID', 'PAID_NOT_ELIGIBLE', 'PAID_TWICE')
""")

display(sql(f"SELECT recon_status, count(*) AS policies, round(sum(payout_due_inr)) AS due_inr, round(sum(paid_inr)) AS paid_inr "
            f"FROM {GOLD}.payout_eligibility GROUP BY 1 ORDER BY 2 DESC"))

# COMMAND ----------

# MAGIC %md ## 2 · Delay hotspots by airline and route

# COMMAND ----------

for level, cols in (("airline", "airline_code, airline_name"), ("route", "route, origin, destination")):
    key = "airline_code" if level == "airline" else "route"
    sql(f"""
    CREATE OR REPLACE TABLE {GOLD}.delay_hotspots_{level}
    COMMENT 'Use case 2: delays and cancellations by {level} (historical, January 2015)'
    AS
    WITH f AS (
      SELECT {cols}, count(*) AS flights,
             sum(CAST(cancelled AS INT)) AS cancelled_flights,
             sum(CASE WHEN NOT cancelled AND departure_delay >= 120 THEN 1 ELSE 0 END) AS delayed_2h_plus,
             sum(CASE WHEN NOT cancelled AND departure_delay >= 180 THEN 1 ELSE 0 END) AS delayed_3h_plus,
             round(avg(CASE WHEN NOT cancelled THEN departure_delay END), 1)            AS avg_departure_delay_min
      FROM {SILVER}.flights GROUP BY {cols}),
    p AS (
      SELECT {key}, count(*) AS policies, sum(CAST(is_eligible AS INT)) AS eligible_policies,
             round(sum(payout_due_inr)) AS payout_due_inr
      FROM {GOLD}.payout_eligibility GROUP BY {key})
    SELECT f.*, round((f.cancelled_flights + f.delayed_2h_plus) / f.flights, 3) AS disruption_rate,
           coalesce(p.policies, 0) AS policies, coalesce(p.eligible_policies, 0) AS eligible_policies,
           coalesce(p.payout_due_inr, 0) AS payout_due_inr
    FROM f LEFT JOIN p USING ({key})
    """)
display(sql(f"SELECT * FROM {GOLD}.delay_hotspots_airline ORDER BY disruption_rate DESC LIMIT 10"))

# COMMAND ----------

# MAGIC %md ## 3 · Loss ratio by plan
# MAGIC Missing premiums are imputed with the plan's median INR premium; customer-cancelled policies earn no premium.

# COMMAND ----------

sql(f"""
CREATE OR REPLACE TABLE {GOLD}.loss_ratio_by_plan
COMMENT 'Use case 3: payouts vs premiums by plan, in INR'
AS
WITH med AS (
  SELECT plan_id, percentile(premium_inr, 0.5) AS median_premium_inr
  FROM {GOLD}.payout_eligibility WHERE premium_inr IS NOT NULL GROUP BY plan_id)
SELECT e.plan_id, max(e.plan_name) AS plan_name,
       count(*) AS policies,
       sum(CASE WHEN e.premium_inr IS NULL AND e.status <> 'CANCELLED' THEN 1 ELSE 0 END) AS premiums_imputed,
       round(sum(CASE WHEN e.status <> 'CANCELLED' THEN coalesce(e.premium_inr, m.median_premium_inr) ELSE 0 END)) AS premium_inr,
       round(sum(e.paid_inr))        AS paid_inr,
       round(sum(e.payout_due_inr))  AS payout_due_inr,
       round(sum(e.paid_inr) / sum(CASE WHEN e.status <> 'CANCELLED' THEN coalesce(e.premium_inr, m.median_premium_inr) ELSE 0 END), 3)
                                     AS loss_ratio_paid,
       round(sum(e.payout_due_inr) / sum(CASE WHEN e.status <> 'CANCELLED' THEN coalesce(e.premium_inr, m.median_premium_inr) ELSE 0 END), 3)
                                     AS loss_ratio_due
FROM {GOLD}.payout_eligibility e JOIN med m ON m.plan_id = e.plan_id
GROUP BY e.plan_id
""")
display(sql(f"SELECT * FROM {GOLD}.loss_ratio_by_plan ORDER BY plan_id"))

# COMMAND ----------

# MAGIC %md ## 5 · Threshold scenario: what if every plan's limit were the scenario threshold?

# COMMAND ----------

sql(f"""
CREATE OR REPLACE TABLE {GOLD}.threshold_scenario
COMMENT 'Use case 5: payout cost under current plan limits vs a single scenario limit'
AS
WITH v AS (
  SELECT e.*,
         h.payout_amount_usd * r.rate_to_inr AS version_payout_inr,
         coalesce(e.airline_code IS NOT NULL AND e.status = 'ACTIVE' AND e.purchase_date < e.travel_date
                  AND (e.cancelled OR e.departure_delay >= {SCENARIO}), false) AS eligible_scenario
  FROM {GOLD}.payout_eligibility e
  JOIN {SILVER}.plans_history h ON h.plan_id = e.plan_id AND e.purchase_date BETWEEN h.valid_from AND h.valid_to
  CROSS JOIN rate_bounds b
  JOIN {SILVER}.exchange_rates r ON r.currency = 'USD' AND r.rate_date = least(greatest(e.travel_date, b.lo), b.hi))
SELECT plan_id, max(plan_name) AS plan_name, {SCENARIO} AS scenario_threshold_min,
       sum(CAST(is_eligible AS INT)) AS eligible_now,
       round(sum(payout_due_inr)) AS cost_now_inr,
       sum(CAST(eligible_scenario AS INT)) AS eligible_scenario,
       round(sum(CASE WHEN eligible_scenario THEN version_payout_inr ELSE 0 END)) AS cost_scenario_inr,
       round(sum(CASE WHEN eligible_scenario THEN version_payout_inr ELSE 0 END) - sum(payout_due_inr)) AS extra_cost_inr
FROM v
GROUP BY plan_id
""")
display(sql(f"SELECT * FROM {GOLD}.threshold_scenario ORDER BY plan_id"))

# COMMAND ----------

# MAGIC %md ## 6 · Payout turnaround (days from flight to first payment)

# COMMAND ----------

sql(f"""
CREATE OR REPLACE TABLE {GOLD}.payout_turnaround
COMMENT 'Use case 6: days between the flight and the first payment'
AS
SELECT coalesce(plan_name, 'ALL PLANS') AS plan_name,
       count(*) AS payments,
       round(avg(turnaround_days), 1) AS avg_days,
       percentile(turnaround_days, 0.5) AS median_days,
       percentile(turnaround_days, 0.9) AS p90_days,
       max(turnaround_days) AS max_days,
       round(avg(CASE WHEN turnaround_days <= 7 THEN 1 ELSE 0 END), 3) AS share_within_7_days
FROM {GOLD}.payout_eligibility
WHERE first_paid_date IS NOT NULL
GROUP BY ROLLUP(plan_name)
""")
display(sql(f"SELECT * FROM {GOLD}.payout_turnaround"))

# COMMAND ----------

# MAGIC %md ## 7 · Multi-currency totals, all in INR

# COMMAND ----------

sql(f"""
CREATE OR REPLACE TABLE {GOLD}.currency_summary
COMMENT 'Use case 7: premiums and payouts by original currency, converted to INR'
AS
WITH prem AS (
  SELECT coalesce(currency, 'MISSING') AS currency, count(*) AS policies,
         round(sum(premium), 2) AS premium_original, round(sum(premium_inr)) AS premium_inr
  FROM {GOLD}.payout_eligibility GROUP BY 1),
pay AS (
  SELECT p.currency, count(*) AS payments, round(sum(p.payout_amount), 2) AS payout_original,
         round(sum(p.payout_amount * r.rate_to_inr)) AS payout_inr
  FROM {SILVER}.payouts p
  JOIN {GOLD}.payout_eligibility e USING (policy_id)
  CROSS JOIN rate_bounds b
  JOIN {SILVER}.exchange_rates r ON r.currency = p.currency AND r.rate_date = least(greatest(e.travel_date, b.lo), b.hi)
  GROUP BY p.currency)
SELECT currency, coalesce(policies, 0) AS policies, premium_original, premium_inr,
       coalesce(payments, 0) AS payments, payout_original, payout_inr
FROM prem FULL OUTER JOIN pay USING (currency)
""")
display(sql(f"SELECT * FROM {GOLD}.currency_summary ORDER BY currency"))

# COMMAND ----------

# MAGIC %md ## 8 · Data quality scorecard

# COMMAND ----------

sql(f"""
CREATE OR REPLACE TABLE {GOLD}.data_quality_scorecard
COMMENT 'Use case 8: problems found in the raw data and how each layer handled them'
AS
WITH raw AS (SELECT * FROM {BRONZE}.policies),
b AS (
  SELECT count(*) AS raw_rows, count(DISTINCT policy_id) AS unique_policies,
         sum(CASE WHEN nullif(trim(premium), '') IS NULL THEN 1 ELSE 0 END) AS null_premium,
         sum(CASE WHEN nullif(trim(currency), '') IS NULL THEN 1 ELSE 0 END) AS null_currency,
         sum(CASE WHEN nullif(trim(status), '') IS NULL THEN 1 ELSE 0 END) AS null_status,
         sum(CASE WHEN nullif(trim(customer_id), '') IS NULL THEN 1 ELSE 0 END) AS null_customer_id,
         sum(CASE WHEN purchase_date RLIKE '^[0-9]{{4}}-' THEN 1 ELSE 0 END) AS fmt_iso,
         sum(CASE WHEN purchase_date RLIKE '^[0-9]{{2}}-' THEN 1 ELSE 0 END) AS fmt_dmy,
         sum(CASE WHEN purchase_date RLIKE '^[0-9]{{2}}/' THEN 1 ELSE 0 END) AS fmt_mdy
  FROM raw),
s AS (
  SELECT sum(CASE WHEN purchase_date IS NULL OR travel_date IS NULL THEN 1 ELSE 0 END) AS unparsed_dates,
         sum(CAST(is_bought_after_flight AS INT)) AS bought_after_flight,
         sum(CASE WHEN currency IS NOT NULL AND currency NOT IN ('USD', 'EUR', 'INR') THEN 1 ELSE 0 END) AS unknown_currency
  FROM {SILVER}.policies),
g AS (
  SELECT sum(CASE WHEN airline_code IS NULL THEN 1 ELSE 0 END) AS unmatched_flights FROM {GOLD}.payout_eligibility),
o AS (
  SELECT count(*) AS orphan_payments FROM {SILVER}.payouts p
  LEFT ANTI JOIN {SILVER}.policies s USING (policy_id))
SELECT 'Raw policy rows' AS metric, CAST(raw_rows AS BIGINT) AS value, 'Bronze' AS layer, 'Loaded as is' AS handling FROM b
UNION ALL
SELECT 'Unique policies' AS metric, CAST(unique_policies AS BIGINT) AS value, 'Silver' AS layer, 'One row per policy_id' AS handling FROM b
UNION ALL
SELECT 'Duplicate rows removed' AS metric, CAST(raw_rows - unique_policies AS BIGINT) AS value, 'Silver' AS layer, 'Kept latest row per policy_id' AS handling FROM b
UNION ALL
SELECT 'Missing premium' AS metric, CAST(null_premium AS BIGINT) AS value, 'Silver/Gold' AS layer, 'Imputed with plan median INR premium in loss ratio' AS handling FROM b
UNION ALL
SELECT 'Missing currency' AS metric, CAST(null_currency AS BIGINT) AS value, 'Silver' AS layer, 'Payout in USD; premium INR left empty' AS handling FROM b
UNION ALL
SELECT 'Missing status' AS metric, CAST(null_status AS BIGINT) AS value, 'Silver' AS layer, 'Set to UNKNOWN, never eligible' AS handling FROM b
UNION ALL
SELECT 'Missing customer_id' AS metric, CAST(null_customer_id AS BIGINT) AS value, 'Silver' AS layer, 'Set to UNKNOWN' AS handling FROM b
UNION ALL
SELECT 'Dates in yyyy-MM-dd' AS metric, CAST(fmt_iso AS BIGINT) AS value, 'Silver' AS layer, 'Parsed' AS handling FROM b
UNION ALL
SELECT 'Dates in dd-MM-yyyy' AS metric, CAST(fmt_dmy AS BIGINT) AS value, 'Silver' AS layer, 'Parsed' AS handling FROM b
UNION ALL
SELECT 'Dates in MM/dd/yyyy' AS metric, CAST(fmt_mdy AS BIGINT) AS value, 'Silver' AS layer, 'Parsed' AS handling FROM b
UNION ALL
SELECT 'Dates that failed to parse' AS metric, CAST(unparsed_dates AS BIGINT) AS value, 'Silver' AS layer, 'Should be 0' AS handling FROM s
UNION ALL
SELECT 'Bought after the flight' AS metric, CAST(bought_after_flight AS BIGINT) AS value, 'Gold' AS layer, 'Not eligible' AS handling FROM s
UNION ALL
SELECT 'Unknown currency codes' AS metric, CAST(unknown_currency AS BIGINT) AS value, 'Silver' AS layer, 'Should be 0' AS handling FROM s
UNION ALL
SELECT 'Policies with no flight record' AS metric, CAST(unmatched_flights AS BIGINT) AS value, 'Gold' AS layer, 'Not eligible, manual review' AS handling FROM g
UNION ALL
SELECT 'Payments for unknown policies' AS metric, CAST(orphan_payments AS BIGINT) AS value, 'Gold' AS layer, 'Should be 0' AS handling FROM o
""")
display(sql(f"SELECT * FROM {GOLD}.data_quality_scorecard"))

# COMMAND ----------

# MAGIC %md ## 9 · Plan history (SCD Type 2) with the policies judged by each version

# COMMAND ----------

sql(f"""
CREATE OR REPLACE TABLE {GOLD}.plan_history
COMMENT 'Use case 9: every plan version and how many policies were judged by it'
AS
SELECT h.plan_id, h.plan_name, h.threshold_minutes, h.payout_amount_usd, h.valid_from, h.valid_to, h.is_current,
       count(e.policy_id) AS policies_judged, coalesce(sum(CAST(e.is_eligible AS INT)), 0) AS eligible_policies
FROM {SILVER}.plans_history h
LEFT JOIN {GOLD}.payout_eligibility e
  ON e.plan_id = h.plan_id AND e.purchase_date BETWEEN h.valid_from AND h.valid_to
GROUP BY ALL
""")
display(sql(f"SELECT * FROM {GOLD}.plan_history ORDER BY plan_id, valid_from"))

# COMMAND ----------

# MAGIC %md ## 10 · Last-minute buying vs buying in advance

# COMMAND ----------

sql(f"""
CREATE OR REPLACE TABLE {GOLD}.last_minute_analysis
COMMENT 'Use case 10: payout rate by how many days before the flight cover was bought (active policies)'
AS
SELECT lead_bucket, count(*) AS policies, sum(CAST(is_eligible AS INT)) AS eligible_policies,
       round(avg(CAST(is_eligible AS INT)), 3) AS payout_rate,
       round(sum(payout_due_inr)) AS payout_due_inr
FROM {GOLD}.payout_eligibility
WHERE status = 'ACTIVE' AND lead_days >= 0
GROUP BY lead_bucket
""")
display(sql(f"SELECT * FROM {GOLD}.last_minute_analysis ORDER BY lead_bucket"))
