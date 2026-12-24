"""The model portfolio: a paper portfolio run on the ranking, by the rule that
was tested, with every trade written down before it happens.

Once a week, on the close of the week's last session, `decide` compares the
holdings with the latest ranking. What it says is traded at the next session's
open. research/strategy.py tests this very function on NSE's files since 2012.
"""
from __future__ import annotations

from collections import Counter

import numpy as np

NAMES = 20             # equal money in each
MAX_PER_INDUSTRY = 3
SELL_UNDER = 0.70      # sold once it is no longer in the top 30% of the list
SIDE = 0.00125         # costs of one trade: 0.25% for the round trip


def decide(rank: np.ndarray, held: list[int], group: list, n: int = NAMES, cap: int = MAX_PER_INDUSTRY, sell_under: float = SELL_UNDER,
           blocked: np.ndarray | None = None) -> tuple[list[int], list[int]]:
    """(sell, buy) for the next open. `rank` is 0 (worst) to 1 for each stock,
    NaN for one that is no longer on the list; `held` and the result are its
    positions in `rank`; `group` its industry. Buys come best first."""
    sell = [j for j in held if not rank[j] >= sell_under]
    keep = {j for j in held if j not in sell}
    used, buy = Counter(group[j] for j in keep), []
    for j in np.argsort(-np.where(np.isfinite(rank), rank, -1.0), kind="stable"):
        if len(keep) + len(buy) >= n or not rank[j] > max(sell_under, 0.5):
            break
        if j in keep or (blocked is not None and blocked[j]) or (cap and used[group[j]] >= cap):
            continue
        buy.append(int(j))
        used[group[j]] += 1
    return sell, buy
