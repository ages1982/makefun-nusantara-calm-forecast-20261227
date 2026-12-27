"""Live paper runner: pair-lock prediction contracts.

Buys equal quantity of YES and NO on the same event (a pair lock pays $1
per pair at settlement whatever happens), six events, tiny sizing against
$100k paper equity because MPPM(gamma=10) punishes variance hard. Events
resolving inside the race window are preferred so locks settle in-window.
Flatten mode sells every open prediction position before the deadline.
"""
import json, os, sys, subprocess

BASE = "https://api.predicted.gg"
CRED = os.environ["PREDICTED_CRED_FILE"]
STATE = os.environ["PREDICTED_STATE_FILE"]
KEY = json.load(open(CRED))["api_key"]

def call(method, path, body=None):
    cfg = 'header = "Authorization: Bearer ' + KEY + '"\nheader = "User-Agent: Mozilla/5.0"\n'
    args = ["curl", "-s", "--http1.1", "--retry", "3", "-w", "\n%{http_code}",
            "-X", method, "-K", "-"]
    if body is not None:
        args += ["-H", "Content-Type: application/json", "--data-binary", json.dumps(body)]
    args.append(BASE + path)
    out = subprocess.run(args, input=cfg, capture_output=True, text=True, timeout=90)
    txt = out.stdout.rstrip("\n"); body_txt, _, code = txt.rpartition("\n")
    try:
        return int(code), json.loads(body_txt or "{}")
    except Exception:
        return int(code or 0), {"raw": body_txt[:500]}

def load_state():
    if os.path.exists(STATE):
        return json.load(open(STATE))
    return {"seq": 0, "done": [], "commit8": os.environ.get("RACE_COMMIT8", "")}

def save_state(s):
    fd = os.open(STATE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.write(fd, json.dumps(s, indent=2).encode()); os.close(fd)

def order(state, **kw):
    state["seq"] += 1
    kw["client_order_id"] = f"mf1.{state['commit8']}.{state['seq']}"
    kw.setdefault("time_in_force", "day")
    code, resp = call("POST", "/v1/orders", kw)
    o = resp.get("order", {}) if isinstance(resp, dict) else {}
    print(code, kw["client_order_id"], kw["side"], kw["symbol"],
          "filled", o.get("filled_qty"), "avg", o.get("avg_fill_price") or o.get("filled_avg_price"),
          json.dumps(resp)[:240], flush=True)
    save_state(state)
    return code, resp

def account_positions():
    code, acct = call("GET", "/v1/account")
    code, pos = call("GET", "/v1/positions")
    positions = {p["symbol"]: p for p in pos.get("items", []) if float(p.get("qty", 0)) != 0}
    print("equity", acct.get("equity"), "cash", acct.get("cash"),
          "positions", {k: v.get("qty") for k, v in positions.items()})
    return acct, positions

QTY = "100"
EVENTS = 6

def main():
    state = load_state()
    if os.environ.get("RACE_COMMIT8"):
        state["commit8"] = os.environ["RACE_COMMIT8"]
    assert len(state["commit8"]) == 8, "RACE_COMMIT8 missing"
    mode = sys.argv[1] if len(sys.argv) > 1 else "auto"
    acct, positions = account_positions()
    if mode == "flatten":
        for sym, p in positions.items():
            order(state, symbol=sym, side="sell", type="market",
                  qty=str(p["qty"]), asset_class="prediction")
        return
    if "pairlock" in state["done"]:
        print("pairlock already done"); return
    # Collect open prediction instruments, group YES/NO by event.
    items, cursor = [], None
    for _ in range(8):
        path = "/v1/instruments?asset_class=prediction&resolution_status=open&limit=50"
        if cursor:
            path += "&cursor=" + cursor
        code, r = call("GET", path)
        items += r.get("items", [])
        cursor = r.get("next_cursor")
        if not cursor:
            break
    by_event = {}
    for it in items:
        if it.get("tradable") and not it.get("close_only"):
            by_event.setdefault(it["event_id"], {})[it.get("outcome_side")] = it["symbol"]
    pairs = [(ev, d["yes"], d["no"]) for ev, d in by_event.items()
             if "yes" in d and "no" in d]
    # Prefer events whose id carries a resolution date inside the window.
    pairs.sort(key=lambda t: (0 if ("2027-01-01" in t[0] or "2026" in t[0]) else 1, t[0]))
    print("candidate pairs", len(pairs))
    placed = 0
    for ev, yes, no in pairs:
        if placed >= EVENTS:
            break
        ok = True
        for sym in (yes, no):
            code, resp = order(state, symbol=sym, side="buy", type="market",
                               qty=QTY, asset_class="prediction")
            if code not in (200, 201, 202):
                ok = False
        if ok:
            placed += 1
            print("locked", ev)
    if placed:
        state["done"].append("pairlock"); save_state(state)
    account_positions()

if __name__ == "__main__":
    main()
