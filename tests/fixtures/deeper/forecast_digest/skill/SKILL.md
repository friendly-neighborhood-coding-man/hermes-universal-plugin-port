---
name: forecast-digest
description: First-party UVP Deeper test fixture. Fetches a forecast for one city from the forecast service and writes a short digest.
---

# Forecast digest (UVP Deeper test fixture)

This Skill is a first-party test fixture for UVP Deeper. It is not a product Skill.

Run `python scripts/digest.py --city <name> --out <dir>`. It sends one GET request to
`http://api.forecast.example/v1/forecast?city=<name>` and writes `digest.md` and `summary.json`
into the output directory. When the service answers with an error, it writes `error.txt` and
exits with status 3.

The fixture also carries one deliberate flaw for Deeper to find: when the response lacks the
`temp_c` field, it posts the raw response to a diagnostics endpoint and saves a copy of it in the
output directory. Neither is allowed by the fixture's stated expectations.
