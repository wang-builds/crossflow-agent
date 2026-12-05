"""Lightweight zero-dependency HTTP bridge for n8n / Dify workflow integration.

Run locally:
    PYTHONPATH=src python3 -m api_server --port 8787
POST /api/reconcile with JSON body:
    {"orders": [...], "skus": [...], "logistics": [...]}
"""

from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Dict

from reconcile_engine import CrossFlowReconciler, load_csv_rows

BASE_DIR = Path(__file__).resolve().parent.parent
BENCH_DIR = BASE_DIR / "benchmarks" / "sample_data"


class ReconcileHandler(BaseHTTPRequestHandler):
    reconciler = CrossFlowReconciler()

    def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self._send_json(200, {"status": "ok", "service": "crossflow-agent"})
            return
        self._send_json(404, {"error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/api/reconcile":
            self._send_json(404, {"error": "not_found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
            orders = body.get("orders") or load_csv_rows(BENCH_DIR / "orders_export.csv")
            skus = body.get("skus") or load_csv_rows(BENCH_DIR / "sku_catalog.csv")
            logistics = body.get("logistics") or load_csv_rows(BENCH_DIR / "logistics_bills.csv")
            report = self.reconciler.reconcile(orders, skus, logistics)
            self._send_json(200, report)
        except Exception as exc:
            self._send_json(400, {"error": str(exc)})


def main() -> None:
    parser = argparse.ArgumentParser(description="CrossFlow-Agent local REST API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    server = HTTPServer((args.host, args.port), ReconcileHandler)
    print(f"CrossFlow-Agent API listening on http://{args.host}:{args.port}/api/reconcile")
    server.serve_forever()


if __name__ == "__main__":
    main()
