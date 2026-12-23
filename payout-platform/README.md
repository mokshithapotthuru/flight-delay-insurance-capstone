# Flight Delay Insurance: Automated Payout Analytics Platform

Data engineering project of the capstone. Raw flight and insurance data flows through a
**Bronze → Silver → Gold** lakehouse on **Azure Databricks**, orchestrated by a **Microsoft Fabric**
pipeline, and is reported in **Power BI**. The Gold tables decide who should be paid, find payment
errors, and answer the 10 business use cases.

```
 CSV files ──► Landing volume ──► BRONZE (Auto Loader) ──► SILVER (clean, dedupe, INR, SCD2, MERGE) ──► GOLD (10 use cases) ──► Power BI
                                                                                                                    └────────► TripShield chatbot
                    ▲                                    Microsoft Fabric pipeline runs notebooks 01 → 08
```

## Business rule

A policy qualifies for a payout when it is **ACTIVE**, was **bought before the flight date**, and the
flight was **cancelled** or **delayed by at least the plan threshold in force on the purchase date**.
The payout is the plan's fixed USD amount (Basic 40, Standard 60, Premium 100), converted to the policy
currency at the flight-date rate.

## The 10 use cases → Gold tables

| # | Use case | Gold table | Answer (stand-in data) |
|---|---|---|---|
| 1 | Payout eligibility | `payout_eligibility` | 1,283 eligible policies, ₹52.7 lakh owed |
| 2 | Delay hotspots | `delay_hotspots_airline`, `delay_hotspots_route` | Atlantic Southeast 29% disrupted |
| 3 | Loss ratio by plan | `loss_ratio_by_plan` | Premium 1.30: losing money |
| 4 | Payout reconciliation | `payout_reconciliation` | 36 unpaid, 38 paid wrongly, 21 paid twice |
| 5 | Threshold scenario (3 h → 2 h) | `threshold_scenario` | +18% payout cost |
| 6 | Payout turnaround | `payout_turnaround` | median 6 days, 69% within 7 days |
| 7 | Multi-currency reporting | `currency_summary` | USD, EUR, INR, all totals in INR |
| 8 | Data quality scorecard | `data_quality_scorecard` | 160 duplicates, ~400 nulls, 3 date formats, 80 bought after the flight |
| 9 | Plan history (SCD Type 2) | `plan_history` | Standard: 180 min → 120 min on 10 Jan 2015 |
| 10 | Last-minute buying | `last_minute_analysis` | 33% payout rate (0–3 days) vs 13% (15+ days) |

## Requirements covered

| Requirement | Where |
|---|---|
| 8,000 records × 9 columns in the main table | `data/policies_batch1.csv` + `policies_batch2.csv` |
| Nulls in premium, currency, status, customer_id | handled in `05_silver_policies_incremental` |
| ~2% duplicate rows (160) | removed in `05` (keep latest per `policy_id`) |
| Three date formats | parsed by pattern in `05` |
| Three currencies converted to INR | `03` (rates), `05` (premiums), `07` (payouts) |
| Bronze with Auto Loader | `02_bronze_autoloader` |
| Incremental processing (batch 2 merged without reloading batch 1) | `02` (file checkpoint) + `05` (stream + MERGE) |
| SCD Type 2 | `04_silver_plans_scd2` |
| Microsoft Fabric pipeline | `fabric/pipeline-content.json` + setup guide step 6 |
| Power BI, 2 pages | `powerbi/POWER_BI_GUIDE.md` |

## Folder layout

```
data_generation/generate_data.py   builds every input file (stand-in or real Kaggle flights); seeded
data/                              the generated CSVs + expected_results.json
notebooks/00_config … 08_validation  Databricks notebooks, run in order
fabric/pipeline-content.json       Fabric Data pipeline (8 Azure Databricks activities)
databricks_job/job.json            same flow as a Databricks Job (optional, for testing in Databricks)
powerbi/POWER_BI_GUIDE.md          connection, DAX measures, the 2 report pages
local_check/reference_pipeline.py  the same rules in plain Python: proves the logic, gives expected numbers
local_check/expected_gold/         expected Gold outputs from the reference run
docs/AZURE_SETUP_GUIDE.md          step-by-step: Azure resources, run, Fabric, Power BI, clean-up
```

## How to run

1. **Generate the data** (already done for the stand-in; rerun with the real Kaggle file before presenting):
   ```bash
   python3 data_generation/generate_data.py --flights /path/to/kaggle/flights.csv
   ```
2. **Check the logic locally** (no Azure needed). All 16 checks should pass:
   ```bash
   python3 local_check/reference_pipeline.py
   ```
3. **Run in Azure**: follow [docs/AZURE_SETUP_GUIDE.md](docs/AZURE_SETUP_GUIDE.md).

## Status

- **Data generator:** run. **Reference check:** 16/16 checks pass.
- **Databricks notebooks, Fabric pipeline and Power BI:** written, but **not yet run in Azure** (no
  workspace was available while building). The first Azure run happens with the setup guide, and
  `08_validation` confirms the results match.

## Data sources

Flights: Kaggle "2015 Flight Delays and Cancellations" (US Department of Transportation, public domain).
The `data/flights.csv` in this repo is a stand-in with the same 31 columns until the real file is used.
Policies, plans, payouts and exchange rates are synthetic, because real policy data is private.
