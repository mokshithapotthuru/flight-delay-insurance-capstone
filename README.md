# Flight Delay Insurance: Capstone Project

Parametric travel insurance: a fixed payout when a covered flight is delayed beyond the plan's
limit or is cancelled. Flight data is real and public (US DOT 2015 Flight Delays, Kaggle); the
insurance data is synthetic because real policy data is private.

| Project | Folder | Status |
|---|---|---|
| **TripShield**: AI policy assistant (RAG chatbot) | [tripshield/](tripshield/) | Built and tested locally (27/27 test questions pass) |
| **Automated Payout Analytics Platform**: Azure Databricks (Bronze/Silver/Gold) + Microsoft Fabric pipeline + Power BI | `payout-platform/` | Next |

## Quick start: TripShield

```bash
cd tripshield
python3 app.py
```

Then open http://localhost:8000. No packages are needed (Python 3.9+). See
[tripshield/README.md](tripshield/README.md) for Azure OpenAI, Azure App Service and Databricks setup, and
[tripshield/USE_CASES.md](tripshield/USE_CASES.md) for the AI use cases and the test questions.
