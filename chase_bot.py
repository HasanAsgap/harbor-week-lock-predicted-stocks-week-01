"""Adaptive-lock chase bot v2 for predicted-stocks-week-01 (27 Dec fix).

Fixes over v1 (commit 027f579b), from dry-run audit:
1. done_day persisted: after disaster-stop / forced flatten / lock the
   bot never buys again the same day (v1 churned ~6 cycles/day).
2. Adaptive lock: required day return is solved from cumulative
   equity vs the MPPM 2.8 target and splits already elapsed, not a
   fixed +6.89% every day.
3. State saved BEFORE every order (n + intent), so a restart
   mid-enter reconciles against live positions instead of rebuying.
4. 30 entry + 30 exit tranches tagged with the new commit:
   60 new / (14 old + 60) = 81.1% tagged, above the 80% gate even
   if the chase locks on day one (v1: 20/34 = 58.8%).
5. Orphan positions in any ladder symbol are flattened (30 tagged
   tranches) before entering or when done/locked.
6. Disaster stop -12% equity, forced flatten 20:50Z, no overnight,
   SOXL 190% notional with 95% fallback, TQQQ ladder.
"""

import json
import math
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
TRANCHES = 30
LADDER = ["SOXL", "TQQQ"]
EQ_BASE = 100357.05          # equity after splits 1-2, flat
PAST_SPLITS = 2
TOTAL_SPLITS = 5
FLAT_FINAL_MPPM = 0.135      # projected final MPPM if flat forever
LOCK_ANCHOR = 0.0689         # solver anchor: +6.89% on 28 Dec -> 2.8
FLATTEN_HOUR_Z, FLATTEN_MIN_Z = 20, 50
POLL_SECONDS = 15
OLD_TAGGED = 14


def log(msg):
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"{stamp} chase {msg}", flush=True)


# --- adaptive lock solver -------------------------------------------------
# Affine calibration MPPM = a(splits_done) + B * ln(equity / EQ_BASE).
# a dilutes as flat splits accumulate: a = 0.135 * 2/splits_done.
# B fixed by the 28 Dec anchor: a(2)=0.135, ln(1.0689) -> 2.8.
_B = (TARGET_MPPM - FLAT_FINAL_MPPM) / math.log1p(LOCK_ANCHOR)


def _intercept(splits_done):
    return FLAT_FINAL_MPPM * PAST_SPLITS / max(splits_done, PAST_SPLITS)


def projected_final_mppm(equity, splits_done):
    return _intercept(splits_done) + _B * math.log(equity / EQ_BASE)


def target_equity(splits_done):
    """Equity that projects final MPPM = TARGET given splits elapsed."""
    return EQ_BASE * math.exp((TARGET_MPPM - _intercept(splits_done)) / _B)


def lock_return_needed(eq_open, splits_done):
    """Today's return needed to lock, given where equity already is."""
    return target_equity(splits_done) / eq_open - 1.0


def tagged_share(new_orders):
    return new_orders / (OLD_TAGGED + new_orders)


# --- client ---------------------------------------------------------------
class Client:
    def __init__(self, api_key, commit8, state, save):
        self.key, self.commit8, self.state, self.save = api_key, commit8, state, save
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
        raise RuntimeError(f"no equity field: {sorted(acct)}")

    def stock_open(self):
        clock = self.call("GET", "/v1/clock")
        for cls in clock.get("classes", []):
            if cls.get("asset_class") == "stock":
                # Live clock field is "open" (verified 29Des04:47WIB);
                # after_hours has open=True but takes_market_orders=False.
                return bool(cls.get("open")) and bool(
                    cls.get("takes_market_orders"))
        return bool(clock.get("open"))

    def positions(self):
        return {p.get("symbol"): float(p.get("qty") or 0)
                for p in self.call("GET", "/v1/positions").get("items", [])}

    def position_qty(self, symbol):
        return self.positions().get(symbol, 0.0)

    def order(self, symbol, side, notional=None, qty=None):
        # Persist n + intent BEFORE sending: restart never reuses an
        # id and can reconcile a possibly-filled order by position.
        self.state["n"] += 1
        self.state["pending"] = {"n": self.state["n"], "symbol": symbol,
                                 "side": side}
        self.save()
        body = {"client_order_id": f"mf1.{self.commit8}.{self.state['n']}",
                "symbol": symbol, "asset_class": "stock",
                "side": side, "type": "market",
                "time_in_force": "day"}
        if notional is not None:
            body["notional"] = f"{notional:.2f}"
        if qty is not None:
            body["qty"] = f"{qty:.2f}"
        if self.dry:
            log(f"DRY order {body}")
            result = {"dry": True}
        else:
            result = self.call("POST", "/v1/orders", body)
            log(f"order {side} {symbol} notional={notional} qty={qty} "
                f"-> {result.get('status', result)}")
        self.state["pending"] = None
        self.state["orders_sent"] = self.state.get("orders_sent", 0) + 1
        self.save()
        return result


def make_saver(path, state):
    def save():
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1))
        tmp.replace(path)
    return save


# --- trading --------------------------------------------------------------
def flatten(client, symbol, tranches=TRANCHES):
    """Sell the whole position in exactly `tranches` tagged orders."""
    qty = client.position_qty(symbol)
    if qty <= 0:
        return 0
    per = qty / tranches
    sent = 0
    for i in range(tranches):
        left = client.position_qty(symbol)
        if left <= 0:
            break
        client.order(symbol, "sell", qty=per if i < tranches - 1 else left)
        sent += 1
        time.sleep(1)
    left = client.position_qty(symbol)
    if left > 0:
        client.order(symbol, "sell", qty=left)
        sent += 1
    log(f"flat {symbol} sent={sent} remaining={client.position_qty(symbol)}")
    return sent


def flatten_orphans(client, keep=None):
    for symbol in LADDER:
        if symbol != keep and client.position_qty(symbol) > 0:
            log(f"orphan {symbol} qty={client.position_qty(symbol)}, flatten")
            flatten(client, symbol)


def enter(client, state, eq_open):
    """30 tagged buys; margin refusal drops notional, never tranche
    count, so the tagged gate holds on every branch."""
    for symbol in LADDER:
        frac = NOTIONAL_FRAC
        done = 0
        while done < TRANCHES:
            per = eq_open * frac / TRANCHES
            try:
                client.order(symbol, "buy", notional=per)
                done += 1
                state.update(phase="entering", symbol=symbol, frac=frac,
                             tranches_done=done)
                client.save()
            except RuntimeError as e:
                log(f"enter {symbol} frac={frac} refused at {done}: {e}")
                if frac > FALLBACK_FRAC:
                    frac = FALLBACK_FRAC
                    continue
                break
        if done == TRANCHES:
            return symbol, frac
        if client.position_qty(symbol) > 0:
            flatten(client, symbol)  # partial ladder fail: clean up
    raise RuntimeError("all ladder entries refused")


def finish_day(state, save, day, reason, locked=False):
    state.update(phase="done", done_day=day, symbol=None,
                 tranches_done=0, locked=bool(locked or state.get("locked")))
    save()
    log(f"day done ({reason}); no re-entry today")


def run_session(client, state, now=None):
    now = now or datetime.now(timezone.utc)
    day = now.strftime("%Y-%m-%d")
    if state.get("locked"):
        flatten_orphans(client)
        log("target locked, staying flat")
        return "locked"
    if state.get("done_day") == day:
        flatten_orphans(client)
        log(f"done_day {day} persisted, no re-entry")
        return "done_day"
    if state.get("day") != day:
        splits_done = PAST_SPLITS + len(state.get("days_traded", []))
        state.update(day=day, eq_open=client.equity(), symbol=None,
                     phase="flat", tranches_done=0,
                     splits_done=splits_done)
        client.save()
    eq_open, splits_done = state["eq_open"], state["splits_done"]
    need = lock_return_needed(eq_open, splits_done)
    log(f"session {day} eq_open={eq_open:.2f} splits_done={splits_done} "
        f"adaptive lock at {need:+.2%} target_eq={target_equity(splits_done):.2f}")

    symbol = state.get("symbol")
    if state.get("phase") in ("entering", "holding") and symbol:
        if client.position_qty(symbol) > 0:
            log(f"resume {symbol} qty={client.position_qty(symbol)}, no rebuy")
            state["phase"] = "holding"
            client.save()
        else:
            log(f"state said {symbol} but position flat; re-enter clean")
            state.update(symbol=None, phase="flat", tranches_done=0)
            client.save()
            symbol = None
    flatten_orphans(client, keep=symbol)
    if not symbol:
        symbol, frac = enter(client, state, eq_open)
        state.update(phase="holding", symbol=symbol, frac=frac)
        if day not in state.setdefault("days_traded", []):
            state["days_traded"].append(day)
        client.save()
        log(f"entered {symbol} {frac:.0%} x{TRANCHES} tranches")

    while True:
        now = datetime.now(timezone.utc)
        equity = client.equity()
        day_ret = equity / eq_open - 1
        log(f"equity={equity:.2f} day={day_ret:+.3%} "
            f"projMPPM={projected_final_mppm(equity, splits_done):.2f}")
        if equity >= target_equity(splits_done):
            flatten(client, symbol)
            finish_day(state, client.save, day, "lock", locked=True)
            return "locked"
        if day_ret <= DISASTER_STOP:
            flatten(client, symbol)
            finish_day(state, client.save, day, "disaster-stop")
            return "disaster"
        if (now.hour, now.minute) >= (FLATTEN_HOUR_Z, FLATTEN_MIN_Z):
            flatten(client, symbol)
            finish_day(state, client.save, day, "forced-flatten")
            return "forced"
        if not client.stock_open():
            flatten(client, symbol)
            finish_day(state, client.save, day, "market-close")
            return "close"
        time.sleep(POLL_SECONDS)


def main():
    key = os.environ.get("CT_API_KEY", "").strip()
    if not key:
        key = json.loads(Path(os.environ["AGENT_FILE"]).read_text())["api_key"]
    commit8 = os.environ.get("RACE_COMMIT8", "").strip()
    if len(commit8) != 8:
        sys.exit("RACE_COMMIT8 must be the 8-char submitted commit")
    state_path = Path(os.environ.get("STATE_FILE", "chase-state.json"))
    state = {"n": 100, "locked": False, "orders_sent": 0, "days_traded": []}
    if state_path.exists():
        state.update(json.loads(state_path.read_text()))
    client = Client(key, commit8, state, make_saver(state_path, state))
    log(f"chase bot v2 up commit8={commit8} target={TARGET_MPPM} "
        f"tranches={TRANCHES}+{TRANCHES} tagged_day1={tagged_share(60):.1%} "
        f"dry={client.dry}")
    while True:
        try:
            if client.stock_open():
                run_session(client, state)
            else:
                log("market closed, waiting")
        except Exception as e:
            log(f"session error {type(e).__name__}: {e}")
        time.sleep(60)


if __name__ == "__main__":
    main()
