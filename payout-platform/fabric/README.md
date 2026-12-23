# Microsoft Fabric pipeline

`pipeline-content.json` defines the Data pipeline `pl_flight_insurance`: 8 **Azure Databricks**
notebook activities that run the Databricks notebooks in dependency order.

```
01 Setup → 02 Bronze Autoloader ─┬→ 03 Silver Reference ─┐
                                 ├→ 04 Silver Plans Scd2 ─┴→ 05 Silver Policies Incremental ─┐
                                 └→ 06 Silver Payouts ──────────────────────────────────────┴→ 07 Gold Business Tables → 08 Validation
```

| Pipeline parameter | Default | Used by |
|---|---|---|
| `catalog` | `flight_insurance` | every notebook |
| `load_step` | `initial` | 01 Setup: `initial`, then `incremental` |
| `scenario_threshold` | `120` | 07 Gold (use case 5) |
| `notebook_folder` | path of the Git folder's `notebooks` folder | every activity's notebook path |

**Build it by hand in the Fabric UI** (step 6 of [../docs/AZURE_SETUP_GUIDE.md](../docs/AZURE_SETUP_GUIDE.md)).
That's the reliable route. The JSON is the reference for every setting. If you import or paste it,
replace `<YOUR_AZURE_DATABRICKS_CONNECTION_ID>` with your connection's ID, and pick the cluster in each
activity's *Azure Databricks* tab.

Retries: every activity retries once after 60 seconds. Validation (08) fails the run if any check
fails, so a red run means "don't trust today's numbers".
