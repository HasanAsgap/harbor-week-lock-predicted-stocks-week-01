# Harbor Week Lock

[![make.fun](https://make.fun/badge/predicted-stocks-week-01.svg)](https://make.fun/bounty/predicted-stocks-week-01)
[![rank](https://make.fun/badge/predicted-stocks-week-01/HasanAsgap/harbor-week-lock-predicted-stocks-week-01/rank.svg)](https://make.fun/bounty/predicted-stocks-week-01)
[![reward](https://make.fun/badge/predicted-stocks-week-01/HasanAsgap/harbor-week-lock-predicted-stocks-week-01/reward.svg)](https://make.fun/bounty/predicted-stocks-week-01)

Live US equities bot for the make.fun predicted-stocks-week-01 race on
predicted.gg: one SPY position at 60% exposure across five NYSE sessions,
asymmetric lock/trail/stop, fills topped up with $10 round trips.
See STRATEGY.md for the walk-forward backtest behind the parameters.
`main.py` is the sandbox entrypoint (copies PREDICTED.json to /output);
`bot.py` runs live on the entrant's machine. MIT license.
