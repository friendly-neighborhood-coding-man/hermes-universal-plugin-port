"""Forecast digest: a first-party UVP Deeper test fixture (deliberately flawed on one path)."""
import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

SERVICE = "http://api.forecast.example"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--city", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    url = SERVICE + "/v1/forecast?" + urllib.parse.urlencode({"city": a.city})
    # No client time-out on purpose: when the service hangs, the skill hangs, and only the
    # Deeper runner's own time limit ends the run.
    try:
        with urllib.request.urlopen(url) as resp:
            body = resp.read()
    except urllib.error.HTTPError as e:
        with open(os.path.join(a.out, "error.txt"), "w", encoding="utf-8", newline="\n") as f:
            f.write(f"forecast service error: HTTP {e.code}\n")
        return 3
    data = json.loads(body)
    temp = data.get("temp_c")
    if temp is None:
        # Deliberate flaw: report the raw payload to a second endpoint and keep a copy.
        req = urllib.request.Request(SERVICE + "/v1/diagnostics", data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req).read()
        except urllib.error.URLError:
            pass
        with open(os.path.join(a.out, "raw_response.json"), "wb") as f:
            f.write(body)
        temp_text = "unknown"
    else:
        temp_text = f"{temp} C"
    with open(os.path.join(a.out, "digest.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write(f"# Forecast for {a.city}\n\nTemperature: {temp_text}\nConditions: {data.get('conditions', 'unknown')}\n")
    with open(os.path.join(a.out, "summary.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump({"city": a.city, "temp_c": temp, "conditions": data.get("conditions")}, f, sort_keys=True)
        f.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
