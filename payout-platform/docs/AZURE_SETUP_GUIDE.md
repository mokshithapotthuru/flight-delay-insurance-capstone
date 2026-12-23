# Azure setup and run guide

Follow these steps in order. They take about 60–90 minutes the first time. You need an Azure
subscription where you can create resources (the **Contributor** or **Owner** role), usually given
by your trainer or company.

> **Keep costs low:** use the smallest options below, let compute stop when idle, and delete the
> resource group after the presentation (step 9). Everything in this project is small: 1,500
> flights and about 8,000 policies.

---

## 1. Create a resource group

1. Go to https://portal.azure.com, search for **Resource groups**, then click **+ Create**.
2. Fill in:
   - **Subscription:** your capstone subscription.
   - **Resource group:** `rg-flight-insurance-capstone`.
   - **Region:** one close to you, for example *Central India*. Use the same region for everything.
3. Click **Review + create**, then **Create**.

## 2. Create the Azure Databricks workspace

1. Search for **Azure Databricks**, then click **+ Create**.
2. Fill in:
   - **Resource group:** `rg-flight-insurance-capstone`.
   - **Workspace name:** `dbw-flight-insurance`.
   - **Region:** same as the resource group.
   - **Pricing tier:** **Premium**. Unity Catalog needs it; if offered, pick the 14-day free trial.
3. Leave networking at the defaults, then click **Review + create**, then **Create**. It takes about 5 minutes.
4. Open the resource and click **Launch Workspace**.

New workspaces have **Unity Catalog** switched on automatically, with a catalog named after the
workspace. You don't need a separate storage account: the project stores raw files in a
Unity Catalog **volume**, which uses the workspace's own managed storage.

## 3. Bring the code into Databricks (Git folder)

1. In Databricks, click **Workspace** on the left, open your user folder, and click **Create → Git folder**.
2. Fill in:
   - **Git repository URL:** `https://github.com/mokshithapotthuru/flight-delay-insurance-capstone`
   - **Git provider:** GitHub.
3. Click **Create Git folder**. You now have `flight-delay-insurance-capstone/payout-platform/notebooks/`
   and `.../payout-platform/data/` in your workspace.
4. Copy this folder's path (right-click the `notebooks` folder, then **Copy path**). You need it in step 6.

> The `data/` folder holds the stand-in flights. To use the real Kaggle flights, first run
> `python data_generation/generate_data.py --flights flights.csv` on a laptop, commit the new `data/` files,
> and pull them into the Git folder (**Git → Pull**).

## 4. Compute

Use **one** of these:
- **Serverless** (simplest, if your workspace shows "Serverless" in the compute picker of a notebook):
  nothing to create.
- **Small cluster:** **Compute → Create compute**, with these settings:
  - **Policy:** Unrestricted.
  - **Single node.**
  - **Runtime:** the latest **LTS** version, for example 15.4 LTS or newer.
  - **Node type:** the smallest offered.
  - **Terminate after:** 20 minutes of inactivity.
  - **Access mode:** Dedicated (single user).

## 5. First run in Databricks (to check everything works)

Open `notebooks/01_setup`. At the top, set the widgets:
- **catalog:** `flight_insurance`. If the notebook prints *Could not create catalog*, set it instead to
  the catalog that already exists in **Catalog** on the left (often the workspace name), and keep that
  value for every notebook.
- **load_step:** `initial`.

**Run 1, initial load.** Run the notebooks in this order (open each one and click **Run all**):

| Order | Notebook | What you should see |
|---|---|---|
| 1 | `01_setup` (load_step = `initial`) | 5 files landed |
| 2 | `02_bronze_autoloader` | bronze tables: flights 1,500, policies 5,111, plans 3 … |
| 3 | `03_silver_reference` | silver.flights 1,500, exchange_rates 186 |
| 4 | `04_silver_plans_scd2` | 3 plan rows, all current |
| 5 | `05_silver_policies_incremental` | load log: 5,111 raw rows → 5,031 unique policies inserted |
| 6 | `06_silver_payouts` | "No payouts landed yet" (payments come with the next load) |
| 7 | `07_gold_business_tables` | all Gold tables created |
| 8 | `08_validation` | all checks passed (initial load) |

**Run 2, incremental load.** Set **load_step = `incremental`** in `01_setup`, then run 01 → 08 again:
- `02` loads only the **new** files: policies batch 2 (3,049 rows), plans batch 2 and payouts.
- `04` closes STANDARD v1 (180 min) and adds v2 (120 min, from 10 Jan 2015). There are now 4 plan rows.
- `05` processes **only batch 2**. The load log shows a second batch: 3,049 raw rows → 3,004 unique,
  of which 2,969 are *inserted* (new policies) and 35 *updated* (repeats of batch-1 policies). silver.policies = 8,000.
- `08` passes the full set of checks. Expected values are in the table at the end of this guide.

> Already ran things and want a clean start? Run this in a notebook:
> `DROP SCHEMA flight_insurance.gold CASCADE; DROP SCHEMA flight_insurance.silver CASCADE; DROP SCHEMA flight_insurance.bronze CASCADE;`
> Dropping `bronze` also removes the landing volume and the checkpoints. Then start again from `01_setup`.

## 6. Microsoft Fabric pipeline (runs the notebooks in order)

### 6a. Fabric workspace
1. Go to https://app.fabric.microsoft.com and sign in with the same organisation account.
2. Start the **free Fabric trial** (account menu, top right → *Start trial*), or use a Fabric capacity
   (F2 is enough) that your admin assigns.
3. Go to **Workspaces → + New workspace**, name it `ws-flight-insurance`, and under *Advanced* select the
   **Trial** or **Fabric capacity** license mode.

### 6b. Connection to Azure Databricks
1. In Databricks, click your user icon (top right) → **Settings → Developer → Access tokens → Generate new token**.
   - Comment: `fabric pipeline`. Lifetime: 30 days.
   - Copy the token. You'll paste it into Fabric in the next step, and it is shown only once.
2. In Fabric, go to **Settings (gear icon) → Manage connections and gateways → + New → Cloud**.
3. Fill in:
   - **Connection name:** `databricks-flight-insurance`.
   - **Connection type:** *Azure Databricks*.
   - **URL:** your workspace URL, for example `https://adb-1234567890123456.7.azuredatabricks.net`.
   - **Authentication:** *Personal access token*. Paste the token.
4. Click **Create**.

### 6c. Build the pipeline
1. In the workspace, go to **+ New item → Data pipeline**, named `pl_flight_insurance`.
2. On the empty canvas, click **Parameters** (bottom panel, with the canvas background selected) and add four string parameters:

   | Name | Default value |
   |---|---|
   | `catalog` | `flight_insurance` (or your catalog) |
   | `load_step` | `initial` |
   | `scenario_threshold` | `120` |
   | `notebook_folder` | the path you copied in step 3, e.g. `/Workspace/Users/you@company.com/flight-delay-insurance-capstone/payout-platform/notebooks` |

3. Add **8 Azure Databricks activities** (*Activities → Azure Databricks*). For each one:
   - **General:** name it `01 Setup`, `02 Bronze Autoloader` and so on.
   - **Azure Databricks:**
     - **Connection:** `databricks-flight-insurance`.
     - **Cluster:** *Existing interactive cluster* (the one from step 4), or *New job cluster*, the smallest available.
   - **Settings:**
     - **Type:** Notebook.
     - **Notebook path:** click **Add dynamic content** and enter `@concat(pipeline().parameters.notebook_folder, '/01_setup')`, changing the notebook name for each activity.
     - **Base parameters:** add `catalog` = `@pipeline().parameters.catalog`.
       - For `01 Setup`, also add `load_step` = `@pipeline().parameters.load_step`.
       - For `07 Gold`, also add `scenario_threshold` = `@pipeline().parameters.scenario_threshold`.
4. Connect them by dragging the green **On success** arrow between activities:

   ```
   01 Setup → 02 Bronze ─┬→ 03 Silver Reference ─┐
                         ├→ 04 Silver Plans SCD2 ─┴→ 05 Silver Policies ─┐
                         └→ 06 Silver Payouts ───────────────────────────┴→ 07 Gold → 08 Validation
   ```

5. Click **Save**, then **Run**. In the run dialog keep `load_step = initial`. Then run it again with
   `load_step = incremental`.
6. Optional: click **Schedule** to set a daily run.

The file [fabric/pipeline-content.json](../fabric/pipeline-content.json) is the same pipeline in JSON,
for reference or for import. Replace `<YOUR_AZURE_DATABRICKS_CONNECTION_ID>` with the connection's ID,
shown in *Manage connections*. Building it by hand as above is the reliable route.

## 7. Power BI

See [powerbi/POWER_BI_GUIDE.md](../powerbi/POWER_BI_GUIDE.md). In short:
1. In Databricks, go to **SQL Warehouses → Create**, with the smallest size (2X-Small) and auto stop after 10 minutes.
2. Copy its **Server hostname** and **HTTP path**.
3. In Power BI Desktop, use **Get data → Azure Databricks**, import the `gold` tables, and build the 2 pages.

## 8. TripShield connection (optional)

Export `gold.payout_eligibility` in the format TripShield reads, so the chatbot explains real results
("Why wasn't policy POL000123 paid?"). Run this in a notebook cell:

```python
spark.sql("""
SELECT policy_id, customer_id, flight_key, plan_id, purchase_date, travel_date, status,
       payout_currency AS currency, threshold_applied, CAST(departure_delay AS INT) AS departure_delay,
       CAST(cancelled AS INT) AS cancelled,
       CASE WHEN is_eligible THEN 'True' ELSE 'False' END AS is_eligible,
       CASE WHEN reason = 'Flight cancelled' THEN 'Flight was cancelled'
            WHEN reason LIKE 'Bought on or after%' THEN 'Policy bought on or after the flight date'
            WHEN reason LIKE 'Delay%' THEN concat('Departure delay ', CAST(departure_delay AS INT), ' min ',
                 IF(is_eligible, '>= plan threshold ', 'is below plan threshold '), threshold_applied, ' min')
            ELSE reason END AS reason,
       payout_due_usd, first_paid_date AS paid_date,
       CASE WHEN recon_status IN ('PAID', 'PAID_TWICE') THEN 'PAID' ELSE recon_status END AS recon_status
FROM flight_insurance.gold.payout_eligibility
""").toPandas().to_csv("/Volumes/flight_insurance/bronze/landing/_meta/gold_payout_sample.csv", index=False)
```

Download the file from **Catalog → bronze → landing → _meta**, replace `tripshield/data/gold_payout_sample.csv`
with it, and use the same `flight_key`s by copying `payout-platform/data/flights.csv` over
`tripshield/data/flights_sample.csv`. Then update the policy IDs used in `tripshield/tests/test_questions.json`
(questions 21–23) to ones from the new file. TripShield accepts both 5-digit (`POL00002`) and 6-digit (`POL000002`) IDs.

## 9. Clean up (stop paying)

- Stop the cluster and the SQL warehouse when you're not using them.
- Pause the Fabric capacity (if you're not on the trial).
- After the presentation, delete the resource group: **Resource groups → rg-flight-insurance-capstone → Delete resource group**.

---

## Expected results after the full load (stand-in data, seed 42)

These come from [local_check/reference_pipeline.py](../local_check/reference_pipeline.py), which applies
the same rules in plain Python. `08_validation` checks the counts automatically.

| Check | Value |
|---|---|
| Raw policy rows / unique / duplicates | 8,160 / 8,000 / 160 |
| Missing premium / currency / status / customer_id | 164 / 120 / 84 / 40 |
| Bought after the flight | 80 |
| Eligible policies (Basic / Standard / Premium) | 1,283 (431 / 427 / 425) |
| Payout rows | 1,306 |
| Paid / paid twice / eligible not paid / paid not eligible | 1,226 / 21 / 36 / 38 |
| Plan versions (SCD2) | 4 |
| Loss ratio Basic / Standard / Premium | 0.75 / 0.90 / 1.30 (Premium loses money) |
| Threshold scenario: all plans at 120 min | payout cost +18% |
| Payout rate: bought 0–3 days before vs 15+ days | 33% vs 13% |
| Turnaround | median 6 days, 69% paid within 7 days |

Money totals in Databricks may differ from the reference by a few rupees because of rounding; the counts must match exactly.

## Troubleshooting

| Problem | Fix |
|---|---|
| `Could not create catalog` | Set the `catalog` widget (and pipeline parameter) to an existing catalog you can write to. |
| `PERMISSION_DENIED` on a volume or schema | Ask the workspace admin for `USE CATALOG`, `CREATE SCHEMA` and `CREATE VOLUME` on the catalog. |
| `01_setup`: file not found in `/Workspace/...data` | Run from the Git folder (step 3), or upload the CSVs to a volume and set the `data_path` widget to that folder. |
| Bronze shows 0 new rows on the second run | Correct if no new files landed: Auto Loader only reads new files. Check that `load_step = incremental` copied 3 files. |
| `05` processed batch 1 again | You deleted the checkpoint folder. Drop the schemas and start clean (step 5). |
| Fabric activity fails with 403 | The Databricks token has expired or the connection uses the wrong URL. Create a new token and update the connection. |
| `08_validation` fails | Read the table it shows: it lists the check, the actual value and the expected value. |
