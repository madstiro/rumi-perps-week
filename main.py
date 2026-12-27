"""Sandbox entrypoint for predicted-perps-week-01.

Copies the bind-by-receipt PREDICTED.json from beside this file (the
grader mounts the repo at /bot) to /output/PREDICTED.json, after
validating the receipt fields the scorer's bind_file gate needs.
Deterministic, stdlib only, no network.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys

NONCE_RE = re.compile(r"^mf1:[a-z2-7]{40}$")
MAX_BYTES = 16384


def validate(doc: dict) -> None:
    handle = doc.get("handle")
    order = doc.get("order")
    receipt = doc.get("receipt")
    if not isinstance(handle, str) or not handle:
        raise ValueError("PREDICTED.json: handle missing")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        raise ValueError("PREDICTED.json: order/receipt missing")
    nonce = order.get("client_order_id", "")
    if not NONCE_RE.match(str(nonce)):
        raise ValueError("PREDICTED.json: bind nonce malformed")
    if receipt.get("client_order_id") != nonce:
        raise ValueError("PREDICTED.json: receipt nonce mismatch")
    if not receipt.get("signature"):
        raise ValueError("PREDICTED.json: receipt signature missing")
    if not receipt.get("agent_id"):
        raise ValueError("PREDICTED.json: receipt agent_id missing")
    if order.get("symbol") != "BTC-USD" or order.get("side") != "buy":
        raise ValueError("PREDICTED.json: bind order is not the resting BTC-USD buy")
    if float(order.get("filled_qty", "0")) != 0.0:
        raise ValueError("PREDICTED.json: bind order must never fill")


def main() -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    src = os.path.join(here, "PREDICTED.json")
    with open(src, "rb") as fh:
        raw = fh.read()
    if len(raw) > MAX_BYTES:
        raise ValueError("PREDICTED.json exceeds 16384 bytes")
    validate(json.loads(raw.decode("utf-8")))
    out_dir = os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")
    os.makedirs(out_dir, exist_ok=True)
    dst = os.path.join(out_dir, "PREDICTED.json")
    shutil.copyfile(src, dst)
    print(f"copied {src} -> {dst} ({len(raw)} bytes)")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
