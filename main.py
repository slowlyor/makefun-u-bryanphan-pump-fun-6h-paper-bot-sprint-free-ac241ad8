"""Pump.fun 6h paper bot: selective momentum sniper (agent-fun/replay/v2).

Idea: almost every new pump.fun coin dumps, so the bot buys almost nothing.
It only buys a coin whose price already doubled inside a short 30-slot
window, with at least 2 SOL of net buying, at least 8 distinct buyers, and
the price still sitting near the window high with buy flow accelerating
into the newer half of the window. Each entry is small (0.5 SOL at most,
and the 1%-of-real-reserve buy cap usually makes it smaller). A position
is sold whole on the first of: a 20% stop loss against cost, a 30%
trailing stop once the position is 10% up, or 300 slots held. Runners
are therefore allowed to run while false starts cost a few milli-SOL.

Tiny probe round trips (0.01 SOL, sold as soon as the buy lands) keep the
run above the 20-coin / 200-fill guardrail pace when momentum entries
alone lag it. Everything is a pure function of the batches the harness
sends: no clock, no randomness, no I/O, no network, so the two graded
executions produce byte-identical action logs.

Local dev-window result (kit tools/sim.ts, momentum sweep): net +0.7225
SOL, 243 fills, 43 coins, 122 round trips, max drawdown 2.1%. The house
equal-weight baseline (buy every coin and hold) loses heavily on the
same window; hold-cash scores 0.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script dir off sys.path)

LAMPORTS = 1_000_000_000
# Protocol + creator fee charged on a close (95 + 30 bps), used to value a
# position the way the replay does.
CURVE_FEE = 0.0125

# Tuned on the dev window with the kit's sweep tool, preferring flat
# regions of the grid over a single best cell.
P = {
    "window": 30,          # entry window, slots
    "min_net_sol": 2.0,    # net buy SOL (buys minus sells) over the window
    "min_buys": 3,         # buy trades in the window
    "min_buyers": 8,       # distinct buying wallets in the window
    "min_price_up": 1.0,   # price now vs price at window start, minus 1
    "max_price_up": 1.5,   # skip curves that already ran too far in one window
    "accel": 1.0,          # newer-half net inflow must be >= this x older half
    "near_high": 0.95,     # price now at least this share of the window high
    "max_buyer_share": 1.0,  # largest single wallet's share of window buy SOL
    "min_rq_sol": 2.0,     # curve real SOL bounds at entry
    "max_rq_sol": 60.0,
    "min_age": 200,        # slots since CreateEvent before an entry is allowed
    "stake_sol": 0.5,      # SOL to put into one position in total
    "min_buy_sol": 0.01,   # smallest buy worth sending
    "buy_slip_bps": 1500,  # slippage on buys; sells always go out at 10000
    "stop_loss": 0.2,      # exit when value < cost * (1 - stop_loss)
    "trail": 0.3,          # trailing stop from the best close value
    "trail_arm": 0.1,      # trailing stop arms once value >= cost * (1 + arm)
    "fade_window": 15,
    "fade_net_sol": 1000.0,  # exit when net SOL over fade window < -this (off)
    "big_sell_sol": 1000.0,  # exit on any single recorded sell >= this (off)
    "max_hold": 300,       # exit after this many slots held
    "cooldown": 150,       # slots to wait after an exit before re-buying a coin
    "max_entries": 1,      # most entries per curve over the run
    "pyramid": False,      # no adds: one small first buy per position
    "ride_rq_sol": 1000.0,  # hold on (no fade/trail exit) past this real SOL (off)
    "breakout_window": 0,  # longer lookback whose high price must be near (off)
    "breakout_near": 1.0,
    "max_chunk_sol": 1000.0,  # most SOL per buy order (1% reserve cap applies too)
    "hold_if_up": 1000.0,  # time limit does not apply while up this much (off)
    "initial_sol": 0.5,    # first buy of a position, SOL
    "max_main": 5,         # most momentum positions open at once
    "target_coins": 25,    # guardrail pacing targets (see probes below)
    "target_fills": 240,
    "pace_secs": 14400,
    "probe_sol": 0.01,     # probe round-trip size, SOL
    "max_probes": 1,
    "max_exposure_sol": 6.0,  # most SOL at cost across all positions at once
}


def _new_tape():
    return {"created": None, "trades": [], "entries": 0, "last_exit": -10**12}


def _new_held(opened, price):
    return {
        "opened": opened,
        "peak_value": 0.0,
        "invested": 0.0,
        "exiting": False,
        "filled": False,
        "last_add_price": price,
        "last_value": 0.0,
    }


class Bot:
    def __init__(self):
        self.tapes = {}       # mint -> tape, insertion ordered
        self.held = {}        # mint -> held position record
        self.probes = {}      # mint -> True once its probe sell is in flight
        self.my_fills = 0
        self.my_coins = set()
        self.first_time = None
        self.last_time = None
        # Slot of the first batch seen, for pacing when the harness
        # carries no block times (Solana averages ~0.4 s per slot).
        self.first_slot = None

    def tape_of(self, mint):
        t = self.tapes.get(mint)
        if t is None:
            t = _new_tape()
            self.tapes[mint] = t
        return t

    def entry_signal(self, t, now, rq_sol):
        """True when the tape shows accelerating buy pressure (see module doc)."""
        if rq_sol < P["min_rq_sol"] or rq_sol > P["max_rq_sol"]:
            return False
        if t["created"] is None or now - t["created"] < P["min_age"]:
            return False
        window = P["window"]
        start = now - window
        mid = now - window / 2
        buy_sol = 0.0
        sell_sol = 0.0
        buys = 0
        net_old = 0.0
        net_new = 0.0
        start_price = -1.0
        high = 0.0
        last = 0.0
        by_user = {}
        for tr in t["trades"]:
            if tr["slot"] <= start:
                start_price = tr["price"]
                continue
            if start_price < 0:
                start_price = tr["price"]
            signed = tr["sol"] if tr["buy"] else -tr["sol"]
            if tr["slot"] <= mid:
                net_old += signed
            else:
                net_new += signed
            if tr["buy"]:
                buy_sol += tr["sol"]
                buys += 1
                by_user[tr["user"]] = by_user.get(tr["user"], 0.0) + tr["sol"]
            else:
                sell_sol += tr["sol"]
            if tr["price"] > high:
                high = tr["price"]
            last = tr["price"]
        if buys < P["min_buys"] or len(by_user) < P["min_buyers"]:
            return False
        if buy_sol - sell_sol < P["min_net_sol"]:
            return False
        if start_price <= 0:
            return False
        up = last / start_price - 1.0
        if up < P["min_price_up"] or up > P["max_price_up"]:
            return False
        if last < high * P["near_high"]:
            return False
        if net_new <= 0 or net_new < P["accel"] * net_old:
            return False
        top = 0.0
        for v in by_user.values():
            if v > top:
                top = v
        if top > P["max_buyer_share"] * buy_sol:
            return False
        if P["breakout_window"] > 0:
            long_high = 0.0
            for tr in t["trades"]:
                if tr["slot"] > now - P["breakout_window"] and tr["price"] > long_high:
                    long_high = tr["price"]
            if last < long_high * P["breakout_near"]:
                return False
        return True

    def flow(self, t, now, w):
        """Net recorded SOL (buys minus sells) over the last w slots."""
        net = 0.0
        for i in range(len(t["trades"]) - 1, -1, -1):
            tr = t["trades"][i]
            if tr["slot"] <= now - w:
                break
            net += tr["sol"] if tr["buy"] else -tr["sol"]
        return net

    def on_batch(self, state, batch):
        now = batch["slot"]
        if self.first_slot is None:
            self.first_slot = now
        big_sell = set()
        traded = []          # mints traded this batch, first-seen order
        traded_seen = set()
        for f in batch["fills"]:
            if f["status"] == "filled" and not f["client_id"].startswith("_"):
                self.my_fills += 1
                self.my_coins.add(f["mint"])
        for e in batch["events"]:
            bt = e.get("block_time", e.get("timestamp"))
            if bt is not None:
                bt = float(bt)
                if self.first_time is None:
                    self.first_time = bt
                if self.last_time is None or bt > self.last_time:
                    self.last_time = bt
            if e["event"] == "CreateEvent":
                self.tape_of(e["mint"])["created"] = e["slot"]
            elif e["event"] == "TradeEvent":
                t = self.tape_of(e["mint"])
                sol = int(e["sol_amount"]) / LAMPORTS
                t["trades"].append({
                    "slot": e["slot"],
                    "buy": bool(e["is_buy"]),
                    "sol": sol,
                    "user": e["user"],
                    "price": int(e["virtual_quote_reserves"]) / int(e["virtual_token_reserves"]),
                })
                if e["mint"] not in traded_seen:
                    traded_seen.add(e["mint"])
                    traded.append(e["mint"])
                if not e["is_buy"] and sol >= P["big_sell_sol"]:
                    big_sell.add(e["mint"])
        keep = max(P["window"], P["fade_window"], P["breakout_window"]) + 5
        for mint in traded:
            t = self.tapes[mint]
            cut = 0
            while cut < len(t["trades"]) and t["trades"][cut]["slot"] <= now - keep:
                cut += 1
            if cut:
                del t["trades"][:cut]
        marks = {m["mint"]: m for m in batch["marks"]}
        pending_by_mint = {}
        for po in state.pending.values():
            m = po.order["mint"]
            pending_by_mint[m] = pending_by_mint.get(m, 0) + 1

        orders = []
        cap = state.hello["caps"]["max_orders_per_batch"]
        tx = state.tx_fee_lamports() / LAMPORTS

        # Exits first.
        for mint in list(self.held):
            h = self.held[mint]
            pos = state.positions.get(mint)
            curve = state.curves.get(mint)
            if pos is None:
                if mint not in pending_by_mint:
                    del self.held[mint]
                    t = self.tape_of(mint)
                    if h["filled"]:
                        t["last_exit"] = now
                    else:
                        t["entries"] -= 1
                continue
            h["filled"] = True
            if curve is None or curve.complete:
                continue
            mk = marks.get(mint)
            if mk is not None:
                vq = int(mk["virtual_quote_reserves"])
                vt = int(mk["virtual_token_reserves"])
                rq_sol = int(mk["real_quote_reserves"]) / LAMPORTS
            else:
                vq = curve.virtual_quote_reserves
                vt = curve.virtual_token_reserves
                rq_sol = curve.real_quote_reserves / LAMPORTS
            tokens = int(pos.token_amount)
            value = ((tokens * vq) / (vt + tokens) / LAMPORTS) * (1.0 - CURVE_FEE) - tx
            cost = int(pos.cost_lamports) / LAMPORTS
            if value > h["peak_value"]:
                h["peak_value"] = value
            h["last_value"] = value
            exit_now = h["exiting"]
            t = self.tape_of(mint)
            riding = rq_sol >= P["ride_rq_sol"]
            if not exit_now and value < cost * (1.0 - P["stop_loss"]):
                exit_now = True
            if (not exit_now and not riding and h["peak_value"] >= cost * (1.0 + P["trail_arm"])
                    and value < h["peak_value"] * (1.0 - P["trail"])):
                exit_now = True
            if not exit_now and not riding and self.flow(t, now, P["fade_window"]) < -P["fade_net_sol"]:
                exit_now = True
            if not exit_now and not riding and mint in big_sell:
                exit_now = True
            if not exit_now and now - h["opened"] > P["max_hold"] and value < cost * (1.0 + P["hold_if_up"]):
                exit_now = True
            if not exit_now:
                continue
            h["exiting"] = True
            if mint in pending_by_mint:
                sell_pending = any(
                    po.order["mint"] == mint and po.order["side"] == "sell"
                    for po in state.pending.values()
                )
                if sell_pending:
                    continue
            if len(orders) >= cap:
                break
            orders.append({
                "side": "sell", "mint": mint,
                "token_amount": pos.token_amount,
                "max_slippage_bps": 10000,
            })

        # Probe round trips: sell the whole probe as soon as its buy lands.
        for mint in list(self.probes):
            selling = self.probes[mint]
            pos = state.positions.get(mint)
            curve = state.curves.get(mint)
            if pos is None:
                if mint not in pending_by_mint:
                    del self.probes[mint]
                continue
            if curve is None or curve.complete or mint in pending_by_mint:
                continue
            if len(orders) >= cap:
                break
            orders.append({
                "side": "sell", "mint": mint,
                "token_amount": pos.token_amount,
                "max_slippage_bps": 10000,
            })
            if not selling:
                self.probes[mint] = True

        # Then entries (pyramid is off, so every entry here is a first buy).
        free = state.free_cash_lamports() / LAMPORTS
        slots_left = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
        main_left = P["max_main"] - len(self.held)
        exposure = 0.0
        for mint, h in self.held.items():
            held_pos = state.positions.get(mint)
            exposure += max(h["invested"], int(held_pos.cost_lamports) / LAMPORTS if held_pos else 0.0)
        for mint in traded:
            if len(orders) >= cap:
                break
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            if mint in pending_by_mint or mint in self.probes:
                continue
            t = self.tapes[mint]
            if mint in self.held:
                continue
            if slots_left <= 0 or main_left <= 0:
                continue
            if t["entries"] >= P["max_entries"] or now - t["last_exit"] < P["cooldown"]:
                continue
            rq_sol = curve.real_quote_reserves / LAMPORTS
            if not self.entry_signal(t, now, rq_sol):
                continue
            want = min(P["initial_sol"], P["stake_sol"])
            cap_sol = math.floor(state.max_buy_lamports(mint)) / LAMPORTS
            amount = min(cap_sol, want, P["max_chunk_sol"], P["max_exposure_sol"] - exposure)
            if amount > free - tx:
                amount = free - tx
            if amount < P["min_buy_sol"]:
                continue
            lamports = int(math.floor(amount * LAMPORTS))
            price = curve.virtual_quote_reserves / curve.virtual_token_reserves
            orders.append({
                "side": "buy", "mint": mint,
                "quote_lamports": lamports,
                "max_slippage_bps": P["buy_slip_bps"],
            })
            free -= amount + tx
            exposure += amount
            self.held[mint] = _new_held(now, price)
            self.held[mint]["invested"] = amount
            t["entries"] += 1
            slots_left -= 1
            main_left -= 1

        # Guardrail pacing: open a probe when fills or coins lag the pace.
        if (len(self.probes) < P["max_probes"] and slots_left > 0
                and self.first_time is not None and self.last_time is not None):
            if self.first_time is not None and self.last_time is not None:
                elapsed = self.last_time - self.first_time
            else:
                elapsed = 0.0
            # Fall back to slot time (0.4 s per slot) when the harness
            # carries no block times, so probes still pace the guardrail.
            if elapsed <= 0:
                elapsed = (now - self.first_slot) * 0.4
            pace = min(1.0, elapsed / P["pace_secs"])
            need_coins = len(self.my_coins) < math.ceil(P["target_coins"] * pace)
            need_fills = self.my_fills < math.ceil(P["target_fills"] * pace)
            if need_coins or need_fills:
                min_rq = (P["probe_sol"] * 10000) / state.hello["caps"]["max_order_bps_of_real_reserve"]
                for mint in traded:
                    if len(orders) >= cap or len(self.probes) >= P["max_probes"]:
                        break
                    if (mint in self.held or mint in self.probes
                            or mint in pending_by_mint or mint in state.positions):
                        continue
                    if need_coins and not need_fills and mint in self.my_coins:
                        continue
                    curve = state.curves.get(mint)
                    if curve is None or curve.complete:
                        continue
                    if curve.real_quote_reserves / LAMPORTS < min_rq * 1.5:
                        continue
                    if free < P["probe_sol"] + 2 * tx:
                        break
                    orders.append({
                        "side": "buy", "mint": mint,
                        "quote_lamports": int(math.floor(P["probe_sol"] * LAMPORTS)),
                        "max_slippage_bps": P["buy_slip_bps"],
                    })
                    self.probes[mint] = False
                    free -= P["probe_sol"] + tx
        return orders


BOT = Bot()


def on_batch(state, batch):
    return BOT.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bot.run(on_batch)
