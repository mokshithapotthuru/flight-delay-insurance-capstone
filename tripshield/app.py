"""TripShield web chat. Standard library only.

Run:   python app.py            then open http://localhost:8000
       python app.py --port 8080
On Azure, the same file runs on Azure App Service (startup command: python app.py --host 0.0.0.0 --port 8000).
"""
import argparse
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tripshield import TripShield

ROOT = Path(__file__).resolve().parent
BOT = TripShield()
PAGE = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
EXAMPLES = [{"group": c.get("group", "Questions"), "question": c["question"]}
            for c in json.loads((ROOT / "tests" / "test_questions.json").read_text(encoding="utf-8"))]
PLANS = [{"name": p["plan_name"].title(), "threshold": int(p["threshold_minutes"]),
          "payout": int(p["payout_amount_usd"]),
          "inr": round(BOT.data.convert(float(p["payout_amount_usd"]), "USD", "INR")[0] or 0), "period": BOT.data.period_label(p).strip(" ()")}
         for p in BOT.data.plan_versions()]


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json"):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._send(200, PAGE, "text/html")
        elif self.path == "/api/info":
            self._send(200, json.dumps({"mode": BOT.mode, "examples": EXAMPLES, "plans": PLANS,
                                        "sections": len(BOT.chunks)}))
        else:
            self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        if self.path != "/api/ask":
            return self._send(404, json.dumps({"error": "not found"}))
        try:
            n = min(int(self.headers.get("Content-Length", 0)), 10_000)
            question = str(json.loads(self.rfile.read(n) or b"{}").get("question", ""))[:1000]
            self._send(200, json.dumps(BOT.ask(question)))
        except Exception as e:  # keep the demo alive on bad input or LLM errors
            self._send(500, json.dumps({"error": str(e)}))

    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=int(os.getenv("PORT", 8000)))
    a = ap.parse_args()
    print(f"TripShield running on http://{a.host}:{a.port}  (mode: {BOT.mode})")
    ThreadingHTTPServer((a.host, a.port), Handler).serve_forever()
