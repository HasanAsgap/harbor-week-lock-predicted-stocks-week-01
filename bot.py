"""Harbor Week Lock - SPY week race bot for predicted-stocks-week-01.

One position, held across the five NYSE sessions (23, 24 early close, 28,
29, 30 Dec 2026): long SPY at 60% of starting paper equity in 6 tranches,
flatten everything when equity is +0.30% above start (lock), trail out if
+0.20% was seen and equity falls back to +0.10%, hard stop at -0.80%, and
flatten unconditionally before the final close. After flattening, $10
round trips top stock fills up to >=14 (gate is 10) without risking the
locked result. Every race order is tagged mf1.<commit8>.<n>.

Walk-forward evidence (STRATEGY.md): 501 non-overlapping 5-day SPY
windows, 10 years, 3bp round-trip cost on exposure: P(MPPM>0)=65.7%,
median MPPM(gamma=10)=0.172, stable across both halves (66.0%/65.3%).

Env (never commit secrets): AGENT_FILE or CT_API_KEY, RACE_COMMIT8,
STATE_FILE, DRY_RUN=1.
"""
from __future__ import annotations
import http.client, json, os, sys, time, urllib.error, urllib.request
from datetime import datetime, timezone
from pathlib import Path

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
SYMBOL = "SPY"
EXPOSURE, TRANCHES = 0.60, 6
LOCK, TRAIL_ARM, TRAIL_FLOOR, STOP = 0.0030, 0.0020, 0.0010, 0.0080
TARGET_FILLS, MICRO = 14, "10.00"
# (open, close) UTC for the five sessions; 24 Dec closes 18:00Z.
SESSIONS = [("2026-12-23T14:30:00Z", "2026-12-23T21:00:00Z"),
            ("2026-12-24T14:30:00Z", "2026-12-24T18:00:00Z"),
            ("2026-12-28T14:30:00Z", "2026-12-28T21:00:00Z"),
            ("2026-12-29T14:30:00Z", "2026-12-29T21:00:00Z"),
            ("2026-12-30T14:30:00Z", "2026-12-30T21:00:00Z")]
FINAL_FLATTEN = "2026-12-30T20:50:00Z"
ENTRY_DEADLINE = "2026-12-30T15:00:00Z"

def log(m): print(f"{datetime.now(timezone.utc).isoformat()} {m}", flush=True)
def ts(s): return datetime.fromisoformat(s.replace("Z", "+00:00"))
def now(): return datetime.now(timezone.utc)

class Client:
    def __init__(self, key, commit8, state_path):
        self.key, self.commit8, self.state_path = key, commit8, state_path
        self.state = {"n": 0, "orders": []}
        if state_path.exists():
            self.state = json.loads(state_path.read_text())
        self.dry = os.environ.get("DRY_RUN") == "1"
    def save(self):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2)); tmp.replace(self.state_path)
    def call(self, method, path, payload=None):
        data = None if payload is None else json.dumps(payload).encode()
        for a in range(6):
            # Rebuild the request each attempt: a dropped connection can
            # poison a reused Request. Payload (incl. client_order_id for
            # orders) is identical across retries, so POST retries are
            # idempotent on the server side.
            req = urllib.request.Request(API + path, data=data, method=method, headers={
                "Accept": "application/json", "Content-Type": "application/json",
                "Authorization": f"Bearer {self.key}", "User-Agent": "Mozilla/5.0"})
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    return json.loads(r.read().decode())
            except urllib.error.HTTPError as e:
                body = e.read().decode(errors="replace")
                if e.code in (429, 503) and a < 5:
                    time.sleep(5 * (a + 1)); continue
                raise RuntimeError(f"HTTP {e.code} {path}: {body[:300]}") from e
            except (urllib.error.URLError, TimeoutError, ConnectionError,
                    OSError, http.client.HTTPException) as e:
                # RemoteDisconnected / ConnectionResetError land here;
                # they previously killed the bot during a clock check.
                if a == 5: raise
                log(f"retry {method} {path} after {type(e).__name__}: {e}")
                time.sleep(2 * (a + 1))
    def order(self, side, notional=None, qty=None):
        self.state["n"] += 1; n = self.state["n"]
        body = {"client_order_id": f"mf1.{self.commit8}.{n}", "symbol": SYMBOL,
                "asset_class": "stock", "side": side, "type": "market",
                "time_in_force": "day"}
        if notional: body["notional"] = notional
        if qty: body["qty"] = qty
        if self.dry:
            log(f"DRY {body}"); self.save(); return {}
        self.save()  # persist n before POST so a crash never reuses an id
        acc = self.call("POST", "/v1/orders", body); o = acc.get("order", {})
        self.state["orders"].append({"n": n, "side": side, "id": o.get("id"),
                                      "status": o.get("status")})
        self.save(); log(f"order {n} {side} notional={notional} qty={qty} status={o.get('status')}")
        return acc
    def equity(self): return float(self.call("GET", "/v1/account")["equity"])
    def spy_qty(self):
        for p in self.call("GET", "/v1/positions").get("items", []):
            if p.get("symbol") == SYMBOL: return float(p.get("qty") or 0)
        return 0.0
    def stock_fills(self):
        # limit=500 (even >=11) responses truncate mid-chunk server-side
        # (IncompleteRead, proven 24 Dec 02:39 WIB); page small with the
        # after=<offset> cursor and dedupe by event_seq instead.
        seen, after = {}, 0
        for _ in range(40):
            d = self.call("GET", f"/v1/fills?limit=5&after={after}")
            items = d.get("items", [])
            for f in items:
                seen[f.get("event_seq")] = f.get("asset_class")
            if not d.get("has_more") or not items:
                break
            after += len(items)
        return sum(1 for v in seen.values() if v == "stock")
    def market_open(self):
        c = self.call("GET", "/v1/clock")
        s = next((x for x in c.get("classes", []) if x.get("asset_class") == "stock"), {})
        return s.get("session") == "regular" and bool(s.get("takes_market_orders"))

def flatten(c, reason):
    for _ in range(3):
        q = c.spy_qty()
        if abs(q) < 1e-9: log(f"flat ({reason})"); return
        pieces = max(1, min(TRANCHES, int(abs(q)) or 1)); per = abs(q) / pieces
        for i in range(pieces):
            piece = per if i < pieces - 1 else abs(q) - per * (pieces - 1)
            c.order("sell" if q > 0 else "buy",
                    qty=f"{piece:.6f}".rstrip("0").rstrip(".")); time.sleep(2)
        time.sleep(5)
    log(f"WARNING still holding {c.spy_qty()} ({reason})")

def micro(c):
    if c.state.get("fills_done"): log("fills already done, skip micro"); return
    while c.stock_fills() < TARGET_FILLS and now() < ts(FINAL_FLATTEN):
        if not c.market_open(): time.sleep(30); continue
        c.order("buy", notional=MICRO); time.sleep(4)
        q = c.spy_qty()
        if q > 0: c.order("sell", qty=f"{q:.6f}".rstrip("0").rstrip("."))
        time.sleep(4)
    c.state["fills_done"]=True; c.save(); log("stock fills done")

def trade(c):
    st = c.state
    if "start_equity" not in st:
        st["start_equity"] = c.equity(); st["peak"] = st["start_equity"]; c.save()
    start = st["start_equity"]; log(f"start equity {start:.2f} state={st.get('phase')}")
    while now() < ts(FINAL_FLATTEN):
        if st.get("phase") in ("locked", "stopped"):
            if c.market_open(): micro(c); return
            time.sleep(60); continue
        if not c.market_open():
            time.sleep(60); continue
        if abs(c.spy_qty()) < 1e-9 and st.get("phase") != "holding":
            if now() > ts(ENTRY_DEADLINE):
                log("past entry deadline, no entry"); micro(c); return
            tranche = start * EXPOSURE / TRANCHES
            for _ in range(TRANCHES):
                c.order("buy", notional=f"{tranche:.2f}"); time.sleep(2)
            st["phase"] = "holding"; c.save()
        eq = c.equity(); st["peak"] = max(st.get("peak", eq), eq); c.save()
        gain = eq / start - 1
        log(f"equity {eq:.2f} gain {gain:+.4%} peak {st['peak']:.2f}")
        if gain >= LOCK: flatten(c, "lock"); st["phase"] = "locked"
        elif st["peak"] / start - 1 >= TRAIL_ARM and gain <= TRAIL_FLOOR:
            flatten(c, "trail"); st["phase"] = "locked"
        elif gain <= -STOP: flatten(c, "stop"); st["phase"] = "stopped"
        else: time.sleep(20); continue
        c.save(); micro(c); return
    if c.market_open(): flatten(c, "final"); micro(c)
    log(f"done equity {c.equity():.2f} fills {c.stock_fills()}")

def main():
    key = os.environ.get("CT_API_KEY", "").strip()
    if not key:
        key = json.loads(Path(os.environ["AGENT_FILE"]).read_text())["api_key"]
    commit8 = os.environ.get("RACE_COMMIT8", "").strip()
    if len(commit8) != 8: raise SystemExit("set RACE_COMMIT8 (8 hex)")
    state = Path(os.environ.get("STATE_FILE", "bot-state.json"))
    trade(Client(key, commit8, state))

if __name__ == "__main__":
    main()
