"""Local web UI for recon.py. Run: python app.py  then open http://127.0.0.1:8000
ponytail: stdlib http.server, single user, localhost only. Swap to FastAPI/Flask when multi-user or auth needed.
"""
import io
import json
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from recon import HEADER, load_rows, reconcile, report_rows

HOST, PORT = "127.0.0.1", 8000
MAX_BODY = 20 * 1024 * 1024  # 20 MB, both CSVs combined
INDEX = Path(__file__).with_name("index.html")


def run(payload):
    days = int(payload.get("days", 3))
    if not 0 <= days <= 31:
        raise ValueError("days must be 0-31")
    bank = load_rows(io.StringIO(payload["bank"].lstrip("\ufeff")), "Bank file")
    ledger = load_rows(io.StringIO(payload["ledger"].lstrip("\ufeff")), "Ledger file")
    matches, ub, ul = reconcile(bank, ledger, days)
    total = lambda rows: sum((r["amount"] for r in rows), Decimal(0))
    return {
        "summary": {
            "bank_rows": len(bank), "ledger_rows": len(ledger),
            "matched": len(matches), "matched_gap": sum(1 for m in matches if m[2]),
            "bank_only": len(ub), "ledger_only": len(ul),
            "bank_total": str(total(bank)), "ledger_total": str(total(ledger)),
            "bank_only_total": str(total(ub)), "ledger_only_total": str(total(ul)),
            "difference": str(total(bank) - total(ledger)),
        },
        "header": HEADER,
        "rows": report_rows(matches, ub, ul),
    }


class Handler(BaseHTTPRequestHandler):
    def send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self.send(200, INDEX.read_bytes(), "text/html; charset=utf-8")
        else:
            self.send(404, b"not found", "text/plain")

    def do_POST(self):
        if self.path != "/api/reconcile":
            return self.send(404, b"not found", "text/plain")
        try:
            n = int(self.headers.get("Content-Length", 0))
            if n <= 0 or n > MAX_BODY:
                raise ValueError("Upload empty or larger than 20 MB")
            payload = json.loads(self.rfile.read(n))
            if not isinstance(payload.get("bank"), str) or not isinstance(payload.get("ledger"), str):
                raise ValueError("Both bank and ledger files are required")
            code, out = 200, run(payload)
        except (ValueError, KeyError, json.JSONDecodeError) as e:
            code, out = 400, {"error": str(e)}
        self.send(code, json.dumps(out).encode(), "application/json")


if __name__ == "__main__":
    print(f"Open http://{HOST}:{PORT}")
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
