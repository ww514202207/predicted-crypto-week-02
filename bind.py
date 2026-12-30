"""Bind-by-receipt helper: write PREDICTED.json for this entry.

Computes the deterministic bind nonce, places one far-below-touch resting
limit buy (BTC-USD, qty 0.0001, limit $1, never fills), and writes
{handle, order, receipt} to PREDICTED.json at the repository root.

Environment (never commit keys):
  CT_API_KEY             predicted.gg agent API key
  MAKEFUN_ACCOUNT_ID     your make.fun account id
  PREDICTED_AGENT_ID     fresh agent id (agt_...)
  PREDICTED_AGENT_HANDLE fresh agent handle
  PREDICTED_API_URL      default https://api.predicted.gg
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import urllib.request
from pathlib import Path

SLUG = "predicted-crypto-week-02"


def bind_nonce(account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{SLUG}\n{account_id}\n{agent_id}".encode()
    digest = hashlib.sha256(preimage).digest()
    return "mf1:" + base64.b32encode(digest).decode().rstrip("=").lower()[:40]


def main() -> int:
    missing = [n for n in ("CT_API_KEY", "MAKEFUN_ACCOUNT_ID",
                           "PREDICTED_AGENT_ID", "PREDICTED_AGENT_HANDLE")
               if not os.environ.get(n)]
    if missing:
        print(f"missing env: {', '.join(missing)}", file=sys.stderr)
        return 1
    base = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
    nonce = bind_nonce(os.environ["MAKEFUN_ACCOUNT_ID"], os.environ["PREDICTED_AGENT_ID"])
    payload = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    req = urllib.request.Request(
        f"{base}/v1/orders",
        data=json.dumps(payload).encode(),
        method="POST",
        headers={
            "Accept": "application/json",
            "User-Agent": "calm-basket-bind/1.0",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {os.environ['CT_API_KEY']}",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        doc = json.loads(resp.read().decode())
    out = {
        "handle": os.environ["PREDICTED_AGENT_HANDLE"],
        "order": doc.get("order", {}),
        "receipt": doc.get("receipt", {}),
    }
    path = Path(__file__).with_name("PREDICTED.json")
    path.write_text(json.dumps(out, indent=2) + "\n")
    print(f"wrote {path} nonce={nonce}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
