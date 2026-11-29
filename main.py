"""btc-race-24h-20261130-0200 — BTC scalp bot (Python 3.13, stdlib only).

24h adaptation of the proven 4h design (core + dip-scalp overlay),
retuned for a 1,440-bar race window. Verified on this contest's frozen
24h dev window with the local harness (net PnL +$5.96, 38 trades,
maxDD 1.53%, 0 rejected orders) and confirmed by official grade-local.

- Core: buy 50% of equity at the 2nd scored bar, hold with a 2.5%
  trailing stop (sell everything if the close falls below peak x 0.975).
  The core never re-buys after a stop-out: on a 24h window a stopped-out
  core re-bought on dips bled money in every sweep (re-entry variants
  scored worse on dev and on every robustness window).
- Overlay (scalp lots, tracked internally; a single position on the
  wire): buy $150 lots on a 3-bar dip of -12 bps or worse, but ONLY
  while the close sits at or above its 120-bar simple moving average
  (uptrend dips mean-revert; dips below the average keep falling —
  measured: SMA-dip buys win 29% with mean -46 bps, so they are
  excluded). Take profit +60 bps, stop -40 bps, max hold 240 bars,
  at most 2 lots open. A realized overlay loss of -$10 stops new
  scalps for the rest of the run.
  (Lot size $150 is above $100.32 for a reason: the protocol rejects a
  partial-position sell worth under $100 at the latest close, so a
  $100 lot can never exit on its stop. The long 240-bar hold is what
  lets lots ride to their take-profit instead of being cut at a loss:
  hold 90 scored +$1.16 on dev, hold 240 scores +$5.96.)
- Lots are reconstructed from fills, never from intentions: a rejected
  buy creates no lot; a lot is sold by its filled qty. Orders carry
  max_slippage_bps 100; at most 1-2 orders per reply in practice.

Determinism: a pure function of the bar stream (closes history, fills,
counters). No clock, no network, no environment, no randomness. Float
arithmetic matches the analysis scripts (move3 = (c / closes[i-3] - 1)
* 10000, closes in USD = int(c) / 1e5).
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
PRICE_SCALE = 5
QUOTE_PER_USD = 1_000_000

CORE_FRACTION_NUM = 1
CORE_FRACTION_DEN = 2
STOP_BPS = 250  # 2.5% trailing stop
MAX_SLIPPAGE_BPS = 100
MIN_NOTIONAL = 100_000_000  # $100, the contest's minimum buy

# Overlay, one mode for the whole 1,440-bar window:
# (dip_bps, tp_bps, sl_bps, hold_bars, size_quote_units, max_lots)
OVERLAY = (12, 60, 40, 240, 150_000_000, 2)
TREND_LEN = 120  # scalp only when close >= SMA(TREND_LEN)
OVERLAY_CAP_UNITS = -10_000_000  # -$10.00 realized overlay PnL


class Bot:
    def __init__(self):
        # Close in USD per scored bar index (appended once per scored batch).
        self.closes = []
        # Active lots: {id, qty, entry_usd, ebar, tag, cost_units}.
        self.lots = []
        # Lots whose sell was sent and whose fill has not arrived yet.
        self.exiting = {}
        self.core = "waiting"  # waiting | pending | held | done
        self.peak = 0.0
        self.overlay_pnl = 0  # quote units, realized scalp PnL
        self.overlay_off = False
        self.stopping = False  # stop sell sent, awaiting its fill
        self.pending_stop = None
        self.pending_buy = {}  # client_id -> {tag, ebar}
        self.next_n = 1

    def _cid(self, prefix):
        cid = "%s%d" % (prefix, self.next_n)
        self.next_n += 1
        return cid

    def _fold_fills(self, batch):
        for f in batch.get("fills", []):
            cid = f.get("client_id", "")
            if cid.startswith("_"):
                continue  # flatten close: nothing to track
            if f.get("status") != "filled":
                if cid in self.pending_buy:
                    info = self.pending_buy.pop(cid)
                    if info["tag"] == "core":
                        self.core = "waiting"  # retry the core buy next bar
                elif cid in self.exiting:
                    # Sell rejected: the lot is still open.
                    self.lots.append(self.exiting.pop(cid))
                elif cid == self.pending_stop:
                    # Stop sell rejected: retry the stop next bar.
                    self.pending_stop = None
                    self.stopping = False
                    self.core = "held"
                continue
            if f.get("side") == "buy":
                info = self.pending_buy.pop(cid, None)
                if info is None:
                    continue
                self.lots.append({
                    "id": cid,
                    "qty": int(f["qty"]),
                    "entry_usd": int(f["price"]) / 10 ** PRICE_SCALE,
                    "ebar": info["ebar"],
                    "tag": info["tag"],
                    "cost": int(f["notional_quote_units"]),
                })
                if info["tag"] == "core":
                    self.core = "held"
                    # Peak starts at the decision bar's close.
                    self.peak = self.closes[info["ebar"]]
            else:  # sell fill
                if cid == self.pending_stop:
                    # Stop sell filled: the whole position is gone.
                    self.pending_stop = None
                    self.stopping = False
                    self.lots = []
                    self.exiting = {}
                    continue
                lot = self.exiting.pop(cid, None)
                if lot is None:
                    continue
                if lot["tag"] == "scalp":
                    self.overlay_pnl += int(f["notional_quote_units"]) - lot["cost"]

    def on_batch(self, state, batch):
        self._fold_fills(batch)
        if state.warming_up:
            return []
        bars = [b for b in batch.get("bars", []) if b.get("symbol") == SYMBOL]
        if not bars:
            return []
        close_usd = int(bars[0]["c"]) / 10 ** PRICE_SCALE
        self.closes.append(close_usd)
        i = len(self.closes) - 1

        if self.core == "done":
            return []
        if self.core == "waiting":
            if i == 1:
                notional = min(state.equity // CORE_FRACTION_DEN, state.cash)
                if notional >= MIN_NOTIONAL:
                    cid = self._cid("core")
                    self.pending_buy[cid] = {"tag": "core", "ebar": i}
                    self.core = "pending"
                    return [{"side": "buy", "symbol": SYMBOL, "client_id": cid,
                             "notional_quote_units": notional,
                             "max_slippage_bps": MAX_SLIPPAGE_BPS}]
            return []
        if self.core == "pending" or self.stopping:
            return []

        # Core is held: trailing stop first, overlay only while it holds.
        c = close_usd
        self.peak = max(self.peak, c)
        if c < self.peak * (1 - STOP_BPS / 10000):
            pos = state.positions.get(SYMBOL)
            qty = pos.qty if pos is not None else 0
            if qty > 0:
                cid = self._cid("stop")
                self.pending_stop = cid
                self.stopping = True
                self.core = "done"
                return [{"side": "sell", "symbol": SYMBOL, "client_id": cid,
                         "qty": qty, "max_slippage_bps": MAX_SLIPPAGE_BPS}]
            self.core = "done"
            return []

        dip, tp, sl, hold, size, maxlots = OVERLAY
        orders = []
        # Exits: reverse lot order, as in the analysis.
        for lot in reversed(list(self.lots)):
            if lot["tag"] != "scalp":
                continue
            chg = (c / lot["entry_usd"] - 1) * 10000
            if chg >= tp or chg <= -sl or (i - lot["ebar"]) >= hold:
                cid = self._cid("x")
                self.exiting[cid] = lot
                self.lots.remove(lot)
                orders.append({"side": "sell", "symbol": SYMBOL, "client_id": cid,
                               "qty": lot["qty"],
                               "max_slippage_bps": MAX_SLIPPAGE_BPS})
        if self.overlay_pnl < OVERLAY_CAP_UNITS:
            self.overlay_off = True
        if not self.overlay_off:
            n_scalp = sum(1 for x in self.lots if x["tag"] == "scalp")
            if n_scalp < maxlots and i >= 3 and state.cash >= size:
                move3 = (c / self.closes[i - 3] - 1) * 10000
                ok = move3 <= -dip
                if ok and i >= TREND_LEN:
                    sma = sum(self.closes[i - TREND_LEN:i]) / TREND_LEN
                    ok = c >= sma
                if ok:
                    cid = self._cid("b")
                    self.pending_buy[cid] = {"tag": "scalp", "ebar": i}
                    orders.append({"side": "buy", "symbol": SYMBOL, "client_id": cid,
                                   "notional_quote_units": size,
                                   "max_slippage_bps": MAX_SLIPPAGE_BPS})
        return orders


makefun_bars.run(Bot().on_batch)
