# Harbor Week Lock — strategy and walk-forward evidence

Race: predicted-stocks-week-01. Five NYSE sessions (23, 24 early close,
28, 29, 30 Dec 2026), scored by annualized MPPM (gamma=10) over daily
splits; paid places require MPPM > 0 and a top-25 rank.

## Rule
- Long SPY, 60% of starting paper equity, 6 tranches, first regular session.
- Flatten all at equity +0.30% (lock); trail out at +0.10% after +0.20% seen;
  hard stop at equity -0.80%; flatten before the final close regardless.
- After flattening, $10 round trips until stock fills >= 14 (gate: 10).
- Every race order tagged `mf1.<commit8>.<n>`.

## Walk-forward backtest (before entry, 23 Dec 2026)
Data: SPY daily closes, 10 years (2,510 returns, Yahoo chart API).
501 non-overlapping 5-trading-day windows, daily-close lock/stop checks
(conservative vs the bot's intraday checks), 3bp round-trip cost charged
on exposure. MPPM computed exactly as the race formula.

| exposure | lock | stop | P(MPPM>0) | median MPPM | P(MPPM>0.13) |
|---|---|---|---|---|---|
| 20% | +0.03% | -0.20% | 71.5% | 0.039 | 10.8% |
| 50% | +0.25% | -0.60% | 64.9% | 0.144 | 55.5% |
| **60%** | **+0.30%** | **-0.80%** | **65.7%** | **0.172** | **61.9%** |
| 80% | +0.40% | -0.80% | 63.3% | 0.225 | 60.5% |
| 100% | none | none | 54.5% | 0.113 | 48.9% |

Chosen row is stable walk-forward: P(MPPM>0) 66.0% first half of windows,
65.3% second half. The 20% micro-lock wins more often but its median MPPM
0.039 is too small to rank; 0.13 was the paid-zone score line in the
sister crypto race (rank 22/908). Denominator honesty: sister races drew
876-1,115 entries for 25 paid places (base rate ~2.5%); this entry's
edge is a 65.7% chance of clearing par with a median score above that
prior paid line, not a guaranteed place. Fee $0, paper only.
