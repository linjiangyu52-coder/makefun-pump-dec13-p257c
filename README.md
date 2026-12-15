# Unbroken Shelf Rider

[![make.fun competition](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/linjiangyu52-coder/makefun-pump-dec13-p257c/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/linjiangyu52-coder/makefun-pump-dec13-p257c/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)

A deterministic paper-trading bot for the make.fun Pump.fun 6h Free Paper
Replay (Dec 13), built on the `pumpfun-replay` template and ranked by
`net_pnl`. Paper money only; no real funds are traded.

## Strategy

Most coins that matter in this replay do it in one unbroken shelf near
their peak, with fresh wallets still arriving; once price slips materially
off that shelf the move is usually over. The bot therefore only buys while
price is still within 18% of the peak, real reserves already hold at least
12 SOL, at least 40 distinct wallets have bought, and fresh-buyer flow is
still expanding. It presses a winning position with at most two extra
cap-sized clips, banks half into a +55% move, trails the rest, cuts a
failed shelf at -11%, and rotates small probe tickets on liquid coins so
the 20-coin guardrail is always covered.

## Run

`main.py` speaks the `agent-fun/replay/v2` protocol on stdin/stdout using
the vendored SDK in `vendor/makefun_bot.py`:

```sh
PYTHONHASHSEED=0 python3 -P -s main.py
```

## License

MIT. See `LICENSE`.
