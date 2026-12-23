# Flight Delay Insurance: Capstone Project

Parametric travel insurance: a fixed payout when a covered flight is delayed beyond the plan's
limit or is cancelled. Flight data is real and public (US DOT 2015 Flight Delays, Kaggle); the
insurance data is synthetic because real policy data is private.

| Project | Folder | Status |
|---|---|---|
| **TripShield**: AI policy assistant (RAG chatbot) | [tripshield/](tripshield/) | Built and tested locally (27/27 test questions pass) |
| **Automated Payout Analytics Platform**: Azure Databricks (Bronze/Silver/Gold) + Microsoft Fabric pipeline + Power BI | [payout-platform/](payout-platform/) | Code, data and guides complete; business logic verified locally (16/16 checks); first Azure run pending |

## Quick start: TripShield

```bash
cd tripshield
python3 app.py
```

Then open http://localhost:8000. No packages are needed (Python 3.9+). See
[tripshield/README.md](tripshield/README.md) for Azure OpenAI, Azure App Service and Databricks setup, and
[tripshield/USE_CASES.md](tripshield/USE_CASES.md) for the AI use cases and the test questions.

## Quick start: payout platform

```bash
cd payout-platform
python3 local_check/reference_pipeline.py
```

That checks the payout rules locally. To run it on Azure Databricks with a Fabric pipeline, follow
[payout-platform/docs/AZURE_SETUP_GUIDE.md](payout-platform/docs/AZURE_SETUP_GUIDE.md).
