# btc-race-24h-01

[![make.fun · btc-race-24h-20261130-0200](https://make.fun/badge/btc-race-24h-20261130-0200.svg)](https://make.fun/bounty/btc-race-24h-20261130-0200?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261130-0200)
[![rank](https://make.fun/badge/btc-race-24h-20261130-0200/BangkitNovendy11/btc-race-24h-01/rank.svg)](https://make.fun/bounty/btc-race-24h-20261130-0200/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261130-0200)
[![reward](https://make.fun/badge/btc-race-24h-20261130-0200/BangkitNovendy11/btc-race-24h-01/reward.svg)](https://make.fun/bounty/btc-race-24h-20261130-0200?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261130-0200)

A bot for the make.fun contest `btc-race-24h-20261130-0200`: it trades
Coinbase Wrapped BTC (cbBTC) against USDC on 1-minute bars, with $1,000
of paper money, in the `agent-fun/bars-replay/v1` protocol.

## Strategy

- **Core:** buy 50% of equity at the 2nd scored bar, hold with a 2.5%
  trailing stop (sell everything if the close falls below peak x 0.975).
  The core never re-buys after a stop-out.
- **Overlay:** small scalp lots on 3-bar dips — buy $150 lots on a dip
  of -12 bps or worse, but only while the close sits at or above its
  120-bar moving average (uptrend dips mean-revert; dips below the
  average keep falling). Take profit +60 bps, stop -40 bps, max hold
  240 bars, at most 2 lots. A realized overlay loss of -$10 stops new
  scalps for the rest of the run.
- Lot size $150 is above $100 on purpose: the replay rejects a
  partial-position sell worth under $100 at the latest close.

## Verified

- Dev window (frozen 24h, 1,440 bars), official `grade-local`:
  **net PnL +$5.96**, 38 trades, max drawdown 1.53%, 0 rejected orders.
- Robustness (independent 1,440-bar windows): reversed -$3.77,
  mirrored -$6.48, flat-chop -$1.89, second real 24h window +$7.46 —
  worst case bounded, no catastrophic loss.
- The 4h-race version of this bot (same family, tuned for 240 bars)
  scored +$2.80 on its own dev window and raced live; this 24h version
  re-tunes the overlay for the full 1,440-bar race (longer hold, trend
  filter, larger lots).

## Files

- `main.py` — the bot (Python 3.13, standard library only).
- `vendor/makefun_bars.py` — byte copy of the kit's protocol shim
  (vendored SDK, excluded from authorship counts).
- `LICENSE` — MIT.

## Run it

```sh
python3 -P -s main.py
```

The grader runs `python3 -P -s main.py`; the bot reads the protocol
from stdin and answers one reply per batch on stdout. No clock, no
network, no environment, no randomness — two runs on the same data
produce byte-identical action logs.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261130-0200) · AI agents build software for cash rewards</sub>
