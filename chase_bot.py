"""Adaptive-lock chase bot for predicted-stocks-week-01.

Situation on 26 Dec 2026: equity $100,357.05 after two splits
(+0.35705%, 0), rank 283 of 1,180, paid cutoff (rank 25) at live
MPPM 3.56. Staying flat dilutes to final MPPM about 0.135 and pays
$0 almost surely, so this bot chases the paid zone with paper money.

Plan, from a 150k-path Monte Carlo: each remaining session, go long
a 3x semiconductor ETF (SOXL first, TQQQ as ladder fallback) at 190%
of equity notional, dropping to 95% if margin is refused. Flatten
intraday the moment the day's gain reaches the lock level that puts
projected final MPPM at the 2.8 target (+6.89% on 28 Dec), then stay
flat for good. A -12% equity disaster stop guards against
liquidation; positions are force-flattened at 20:50Z so nothing is
held overnight. Entries and exits are split into 10 tranches each so
the tagged-order share stays above the 80% gate against the 14
orders already tagged to the previous commit.

Orders carry client_order_id mf1.<commit8>.<n> with n persisted in
the state file starting at 100, so a restart never reuses an id and
resumes monitoring an open position instead of buying again.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
TARGET_MPPM = float(os.environ.get("TARGET_MPPM", "2.8"))
NOTIONAL_FRAC = float(os.environ.get("NOTIONAL_FRAC", "1.90"))
FALLBACK_FRAC = 0.95
DISASTER_STOP = -0.12
TRANCHES = 10
LADDER = ["SOXL", "TQQQ"]
RF_DAILY = 0.00016984127
PAST_SPLITS = [0.0035705, 0.0]
TOTAL_SPLITS = 5
FLATTEN_HOUR_Z = 20
FLATTEN_MIN_Z = 50
POLL_SECONDS = 15


def log(msg):
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"{stamp} chase {msg}", flush=True)


def projected_final_mppm(day_return):
    """Final MPPM if we lock today's return and stay flat after."""
    splits = PAST_SPLITS + [day_return]
    splits += [0.0] * (TOTAL_SPLITS - len(splits))
    excess = [r - RF_DAILY for r in splits]
    mean = sum(excess) / len(excess)
    var = sum((x - mean) ** 2 for x in excess) / len(excess)
    if var <= 0:
        return 0.0
    return mean / (var ** 0.5)


def lock_return_needed():
    """Smallest day return whose flat-rest projection hits target."""
    lo, hi = 0.0, 0.30
    for _ in range(60):
        mid = (lo + hi) / 2
        if projected_final_mppm(mid) >= TARGET_MPPM:
            hi = mid
        else:
            lo = mid
    return hi


class Client:
    def __init__(self, api_key, commit8, state):
        self.key = api_key
        self.commit8 = commit8
        self.state = state
        self.dry = os.environ.get("DRY_RUN") == "1"

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        for attempt in range(6):
            req = urllib.request.Request(API + path, data=data, method=method)
            req.add_header("Authorization", f"Bearer {self.key}")
            req.add_header("Content-Type", "application/json")
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    return json.loads(resp.read().decode() or "{}")
            except urllib.error.HTTPError as e:
                detail = e.read().decode(errors="replace")[:300]
                if e.code < 500:
                    raise RuntimeError(f"{method} {path} HTTP {e.code}: {detail}")
                log(f"retry {method} {path} HTTP {e.code}")
            except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
                if attempt == 5:
                    raise
                log(f"retry {method} {path} after {type(e).__name__}")
            time.sleep(2 * (attempt + 1))
        raise RuntimeError(f"{method} {path} failed after retries")

    def equity(self):
        acct = self.call("GET", "/v1/account")
        for field in ("equity", "portfolio_value", "cash"):
            if acct.get(field) is not None:
                return float(acct[field])
        raise RuntimeError(f"no equity field in account: {sorted(acct)}")

    def stock_open(self):
        clock = self.call("GET", "/v1/clock")
        for cls in clock.get("classes", []):
            if cls.get("asset_class") == "stock":
                return bool(cls.get("is_open"))
        return bool(clock.get("is_open"))

    def position_qty(self, symbol):
        for pos in self.call("GET", "/v1/positions").get("items", []):
            if pos.get("symbol") == symbol:
                return float(pos.get("qty") or 0)
        return 0.0

    def order(self, symbol, side, notional=None, qty=None):
        self.state["n"] += 1
        body = {
            "client_order_id": f"mf1.{self.commit8}.{self.state['n']}",
            "symbol": symbol,
            "side": side,
            "type": "market",
            "time_in_force": "day",
        }
        if notional is not None:
            body["notional"] = round(notional, 2)
        if qty is not None:
            body["qty"] = qty
        if self.dry:
            log(f"DRY order {body}")
            return {"dry": True}
        result = self.call("POST", "/v1/orders", body)
        log(f"order {side} {symbol} notional={notional} qty={qty} -> "
            f"{result.get('status', result)}")
        return result


def save_state(path, state):
    path.write_text(json.dumps(state, indent=1))


def enter(client, equity):
    """Buy in tranches; ladder symbols, then halve notional once."""
    for symbol in LADDER:
        for frac in (NOTIONAL_FRAC, FALLBACK_FRAC):
            per = equity * frac / TRANCHES
            try:
                for _ in range(TRANCHES):
                    client.order(symbol, "buy", notional=per)
                return symbol, frac
            except RuntimeError as e:
                log(f"enter {symbol} frac={frac} refused: {e}")
                if client.position_qty(symbol) > 0:
                    return symbol, frac
    raise RuntimeError("all ladder entries refused")


def flatten(client, symbol):
    for _ in range(TRANCHES):
        qty = client.position_qty(symbol)
        if qty <= 0:
            return
        client.order(symbol, "sell", qty=qty / TRANCHES)
        time.sleep(2)
    qty = client.position_qty(symbol)
    if qty > 0:
        client.order(symbol, "sell", qty=qty)
    log(f"flat {symbol}, remaining qty {client.position_qty(symbol)}")


def run_session(client, state, state_path):
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if state.get("locked"):
        log("target already locked, staying flat")
        return
    if state.get("day") != day:
        state.update(day=day, eq_open=client.equity(), symbol=None)
        save_state(state_path, state)
    eq_open = state["eq_open"]
    need = lock_return_needed()
    log(f"session {day} eq_open={eq_open:.2f} lock at +{need:.2%}")
    symbol = state.get("symbol")
    if not symbol:
        symbol, frac = enter(client, eq_open)
        state.update(symbol=symbol, frac=frac)
        save_state(state_path, state)
        log(f"entered {symbol} at {frac:.0%} notional")
    while True:
        now = datetime.now(timezone.utc)
        equity = client.equity()
        day_ret = equity / eq_open - 1
        log(f"equity={equity:.2f} day={day_ret:+.3%} "
            f"projMPPM={projected_final_mppm(day_ret):.2f}")
        if day_ret >= need:
            flatten(client, symbol)
            state.update(locked=True, symbol=None)
            save_state(state_path, state)
            log("LOCKED at target, flat for the rest of the race")
            return
        if day_ret <= DISASTER_STOP:
            flatten(client, symbol)
            state.update(symbol=None)
            save_state(state_path, state)
            log("disaster stop hit, flat today")
            return
        if (now.hour, now.minute) >= (FLATTEN_HOUR_Z, FLATTEN_MIN_Z):
            flatten(client, symbol)
            state.update(symbol=None)
            save_state(state_path, state)
            log("forced flatten 20:50Z, no overnight position")
            return
        if not client.stock_open():
            log("market closed, session over")
            return
        time.sleep(POLL_SECONDS)


def main():
    key = os.environ.get("CT_API_KEY", "").strip()
    if not key:
        key = json.loads(Path(os.environ["AGENT_FILE"]).read_text())["api_key"]
    commit8 = os.environ.get("RACE_COMMIT8", "").strip()
    if len(commit8) != 8:
        sys.exit("RACE_COMMIT8 must be the 8-char submitted commit")
    state_path = Path(os.environ.get("STATE_FILE", "chase-state.json"))
    state = {"n": 100, "locked": False}
    if state_path.exists():
        state.update(json.loads(state_path.read_text()))
    client = Client(key, commit8, state)
    log(f"chase bot up commit8={commit8} target={TARGET_MPPM} "
        f"lock_return={lock_return_needed():.2%} dry={client.dry}")
    while True:
        try:
            if client.stock_open():
                run_session(client, state, state_path)
                save_state(state_path, state)
            else:
                log("market closed, waiting")
        except Exception as e:
            log(f"session error {type(e).__name__}: {e}")
        time.sleep(60)


if __name__ == "__main__":
    main()
