# Power BI: two dashboard pages on the Gold tables

## Connect

**Option A: Power BI Desktop (Windows)**
1. In Databricks, go to **SQL Warehouses → Create SQL warehouse**:
   - Size: 2X-Small.
   - Auto stop: 10 minutes.
   - Then open **Connection details** and copy the *Server hostname* and *HTTP path*.
2. In Power BI Desktop, go to **Get data → Azure Databricks** and paste the hostname and HTTP path.
   - Choose **Import**.
   - Sign in with **Microsoft Entra ID** (your organisation account).
3. In the navigator, open `flight_insurance` → `gold` and tick these tables:
   - `payout_eligibility`, `payout_reconciliation`, `loss_ratio_by_plan`, `threshold_scenario`
   - `payout_turnaround`, `currency_summary`, `delay_hotspots_airline`, `delay_hotspots_route`
   - `data_quality_scorecard`, `plan_history`, `last_minute_analysis`
4. Click **Load**, then **Publish** to the Fabric workspace `ws-flight-insurance`.

**Option B: in Fabric, no Desktop (works on a Mac)**
In the Fabric workspace, go to **+ New item → Mirrored Azure Databricks catalog**, pick the `flight_insurance`
catalog and the `gold` schema, then **Create**. Open its SQL analytics endpoint, click **New semantic model**
with the Gold tables, and **Create report** to build the pages in the browser.

## Relationships

Most visuals use one table each, so few relationships are needed:
- `payout_reconciliation[policy_id]` → `payout_eligibility[policy_id]` (many-to-one)
- `delay_hotspots_airline[airline_code]` → `payout_eligibility[airline_code]` (one-to-many, single direction)

## DAX measures (create a table `_Measures` and add these)

```DAX
Total Policies      = COUNTROWS ( payout_eligibility )
Eligible Policies   = CALCULATE ( COUNTROWS ( payout_eligibility ), payout_eligibility[is_eligible] = TRUE () )
Payout Rate         = DIVIDE ( [Eligible Policies], [Total Policies] )
Payout Due (INR)    = SUM ( payout_eligibility[payout_due_inr] )
Paid (INR)          = SUM ( payout_eligibility[paid_inr] )
Premium (INR)       = SUM ( loss_ratio_by_plan[premium_inr] )
Loss Ratio          = DIVIDE ( SUM ( loss_ratio_by_plan[paid_inr] ), [Premium (INR)] )

Eligible Not Paid   = CALCULATE ( COUNTROWS ( payout_eligibility ), payout_eligibility[recon_status] = "ELIGIBLE_NOT_PAID" )
Paid Not Eligible   = CALCULATE ( COUNTROWS ( payout_eligibility ), payout_eligibility[recon_status] = "PAID_NOT_ELIGIBLE" )
Paid Twice          = CALCULATE ( COUNTROWS ( payout_eligibility ), payout_eligibility[recon_status] = "PAID_TWICE" )
Amount To Pay (INR)     = SUM ( payout_reconciliation[amount_to_pay_inr] )
Amount To Recover (INR) = SUM ( payout_reconciliation[amount_to_recover_inr] )

Avg Turnaround (days)   = AVERAGE ( payout_eligibility[turnaround_days] )
Paid Within 7 Days %    = DIVIDE (
                              CALCULATE ( COUNTROWS ( payout_eligibility ), payout_eligibility[turnaround_days] <= 7 ),
                              CALCULATE ( COUNTROWS ( payout_eligibility ), NOT ISBLANK ( payout_eligibility[turnaround_days] ) ) )
Scenario Extra Cost (INR) = SUM ( threshold_scenario[extra_cost_inr] )
Scenario Cost Change %    = DIVIDE ( SUM ( threshold_scenario[cost_scenario_inr] ), SUM ( threshold_scenario[cost_now_inr] ) ) - 1
Disruption Rate     = DIVIDE ( SUM ( delay_hotspots_airline[cancelled_flights] ) + SUM ( delay_hotspots_airline[delayed_2h_plus] ),
                               SUM ( delay_hotspots_airline[flights] ) )
```

Format the INR measures as currency with the ₹ symbol and 0 decimals, and the % measures as percentages.

## Page 1: "Payouts & Loss"

| Area | Visual | Fields |
|---|---|---|
| Top row | 5 cards | Eligible Policies, Payout Due (INR), Paid (INR), Loss Ratio, Avg Turnaround (days) |
| Left | Clustered bar: **Loss ratio by plan** | `loss_ratio_by_plan[plan_name]`, `loss_ratio_paid`; add a constant line at 1.0 (above = losing money) |
| Middle | Table: **Reconciliation** | `payout_reconciliation`: action, policy_id, plan_name, amount_to_pay_inr, amount_to_recover_inr |
| Middle | 3 cards | Eligible Not Paid, Paid Not Eligible, Paid Twice |
| Right | Clustered column: **Threshold scenario** | `threshold_scenario[plan_name]`, `cost_now_inr`, `cost_scenario_inr`; card: Scenario Cost Change % |
| Bottom | Stacked bar: **Currency** | `currency_summary[currency]`, `premium_inr`, `payout_inr` |
| Slicers | Plan, Travel date | `payout_eligibility[plan_name]`, `payout_eligibility[travel_date]` |

## Page 2: "Delays & Data Quality"

| Area | Visual | Fields |
|---|---|---|
| Top left | Bar: **Airline disruption** | `delay_hotspots_airline[airline_name]`, `disruption_rate` (sorted descending) |
| Top right | Table: **Top routes** | `delay_hotspots_route`: route, flights, cancelled_flights, delayed_2h_plus, disruption_rate (Top N = 10) |
| Middle left | Column: **Last-minute buying** | `last_minute_analysis[lead_bucket]`, `payout_rate` |
| Middle right | Table: **Plan history (SCD2)** | `plan_history`: plan_name, threshold_minutes, valid_from, valid_to, is_current, policies_judged |
| Bottom | Table: **Data quality scorecard** | `data_quality_scorecard`: metric, value, layer, handling |
| Card | Disruption Rate | measure |

## Story to tell with the numbers (stand-in data)

- **Premium loses money:** a loss ratio of about 1.30 means it pays out ₹1.30 for every ₹1 of premium.
- **Leakage:** 36 customers are owed money, 38 were paid when they shouldn't have been (most are old Standard
  policies paid with the new 2-hour rule, which is exactly what SCD Type 2 prevents), and 21 were paid twice.
- **Rule change cost:** a 2-hour limit on every plan would raise payout cost by about 18%.
- **Last-minute buyers** are paid about 33% of the time, versus about 13% for those who buy 15+ days ahead.
  That suggests a pricing rule or a minimum purchase window.
