"""cbBTC 24-hour race bot.

Two sleeves, both long-only, both sized in micro-USDC (quote units):

- Core sleeve: buy 50% of equity on the first tradable bar, then ride it with a
  2.5% trailing stop measured from the highest close since entry. Once the stop
  fires the core is gone for good; it never buys back in.
- Overlay sleeve: small $150 scalp lots, at most 2 open at once. A lot opens
  only when the market is both dipping and still in an uptrend: the close has
  fallen at least 12 bps over the last 3 bars, and the close sits at or above
  its 120-bar average. A lot closes at +60 bps (take profit), -40 bps (stop
  loss), or after 240 bars, whichever comes first. If the overlay's realised
  loss ever reaches $10, it stops opening new lots.

All prices are integers at the symbol's price scale; all comparisons are done
in integer arithmetic so the two grading runs agree byte for byte. No clock,
no environment, no randomness.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"

# --- strategy constants -------------------------------------------------
CORE_BPS = 5000            # core sleeve: 50% of equity
TRAIL_NUM = 975            # trailing stop: sell at 97.5% of the peak close
TRAIL_DEN = 1000
LOT_NOTIONAL = 150_000_000  # overlay lot size: $150 in quote units
DIP_BPS = 12               # overlay entry: 3-bar dip of at least 12 bps
SMA_BARS = 120             # overlay trend filter: 120-bar average of closes
TP_BPS = 60                # overlay take profit: +60 bps from the fill price
SL_BPS = 40                # overlay stop loss: -40 bps from the fill price
MAX_HOLD_BARS = 240        # overlay max holding time, in bars
MAX_LOTS = 2               # overlay: at most 2 lots open at once
LOSS_CAP_UNITS = -10_000_000  # overlay: stop new entries at -$10 realised
SLIPPAGE_BPS = 500         # max slippage allowed on any order (5%)


class Bot:
    """Holds the bot's whole state: price history, core sleeve, overlay lots."""

    def __init__(self):
        self.closes = []          # every close seen, warm-up included
        # Core sleeve: idle -> buy_pending -> held -> sell_pending -> done.
        self.core_state = "idle"
        self.core_qty = 0
        self.core_peak = 0        # highest close since the core was filled
        self.core_buy_cid = None
        self.core_sell_cid = None
        # Overlay lots, keyed by the client id of the order that opened them.
        self.lots = []            # open lots
        self.pending_buys = {}    # client_id -> True (buy sent, fill not seen)
        self.pending_sells = {}   # client_id -> lot (sell sent, fill not seen)
        self.overlay_pnl = 0      # overlay realised PnL, quote units

    # -- fills -----------------------------------------------------------
    def _on_fill(self, fill):
        cid = fill.get("client_id")
        status = fill.get("status")
        if cid == self.core_buy_cid:
            self.core_buy_cid = None
            if status == "filled":
                self.core_state = "held"
                self.core_qty = int(fill["qty"])
                self.core_peak = int(fill["price"])
            else:
                self.core_state = "idle"  # rejected: try again next bar
        elif cid == self.core_sell_cid:
            self.core_sell_cid = None
            if status == "filled":
                self.core_state = "done"
                self.core_qty = 0
            else:
                self.core_state = "held"  # rejected: still holding
        elif cid in self.pending_buys:
            del self.pending_buys[cid]
            if status == "filled":
                self.lots.append({
                    "qty": int(fill["qty"]),
                    "entry_price": int(fill["price"]),
                    "entry_seq": int(fill["decided_bar"]),
                    "buy_cost": int(fill["notional_quote_units"])
                    + int(fill["fee_quote_units"]),
                })
        elif cid in self.pending_sells:
            lot = self.pending_sells.pop(cid)
            if status == "filled":
                proceeds = int(fill["notional_quote_units"]) - int(fill["fee_quote_units"])
                self.overlay_pnl += proceeds - lot["buy_cost"]
            else:
                self.lots.append(lot)  # rejected: the lot is still open

    # -- per-bar decisions ------------------------------------------------
    def on_batch(self, state, batch):
        close = state.close(SYMBOL)
        if close is not None:
            self.closes.append(close)
        for fill in batch.get("fills", []):
            self._on_fill(fill)
        if state.warming_up or close is None:
            return []

        orders = []
        self._core(state, close, orders)
        self._overlay_exits(state, close, orders)
        self._overlay_entries(state, close, orders)
        return orders

    def _core(self, state, close, orders):
        if self.core_state == "idle":
            notional = state.equity * CORE_BPS // 10_000
            if notional >= 1_000_000 and state.cash >= notional:
                cid = state.client_id()
                self.core_buy_cid = cid
                self.core_state = "buy_pending"
                orders.append({
                    "side": "buy",
                    "symbol": SYMBOL,
                    "client_id": cid,
                    "notional_quote_units": notional,
                    "max_slippage_bps": SLIPPAGE_BPS,
                })
        elif self.core_state == "held":
            if close > self.core_peak:
                self.core_peak = close
            # Trailing stop: the close has fallen 2.5% from the peak.
            if close * TRAIL_DEN <= self.core_peak * TRAIL_NUM:
                cid = state.client_id()
                self.core_sell_cid = cid
                self.core_state = "sell_pending"
                orders.append({
                    "side": "sell",
                    "symbol": SYMBOL,
                    "client_id": cid,
                    "qty": self.core_qty,
                    "max_slippage_bps": SLIPPAGE_BPS,
                })

    def _overlay_exits(self, state, close, orders):
        still_open = []
        for lot in self.lots:
            entry = lot["entry_price"]
            take_profit = close * 10_000 >= entry * (10_000 + TP_BPS)
            stop_loss = close * 10_000 <= entry * (10_000 - SL_BPS)
            too_old = state.seq - lot["entry_seq"] >= MAX_HOLD_BARS
            if take_profit or stop_loss or too_old:
                cid = state.client_id()
                self.pending_sells[cid] = lot
                orders.append({
                    "side": "sell",
                    "symbol": SYMBOL,
                    "client_id": cid,
                    "qty": lot["qty"],
                    "max_slippage_bps": SLIPPAGE_BPS,
                })
            else:
                still_open.append(lot)
        self.lots = still_open

    def _overlay_entries(self, state, close, orders):
        open_count = len(self.lots) + len(self.pending_buys)
        if open_count >= MAX_LOTS:
            return
        if self.overlay_pnl <= LOSS_CAP_UNITS:
            return
        if len(self.closes) < SMA_BARS:
            return
        # Trend filter: the close must sit at or above its 120-bar average.
        sma_sum = sum(self.closes[-SMA_BARS:])
        if close * SMA_BARS < sma_sum:
            return
        # Dip: the close must be at least 12 bps below the close 3 bars ago.
        # closes[-1] is the current bar, so 3 bars ago is closes[-4].
        close_3ago = self.closes[-4]
        if close * 10_000 > close_3ago * (10_000 - DIP_BPS):
            return
        if state.cash < LOT_NOTIONAL:
            return
        cid = state.client_id()
        self.pending_buys[cid] = True
        orders.append({
            "side": "buy",
            "symbol": SYMBOL,
            "client_id": cid,
            "notional_quote_units": LOT_NOTIONAL,
            "max_slippage_bps": SLIPPAGE_BPS,
        })


makefun_bars.run(Bot().on_batch)
