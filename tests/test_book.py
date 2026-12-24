"""The weekly rule of the model portfolio."""
import numpy as np

from quantscreener import book as bk


def test_first_review_fills_the_book_best_first():
    rank = np.linspace(0.01, 1.0, 100)
    group = [f"I{j % 25}" for j in range(100)]
    sell, buy = bk.decide(rank, [], group)
    assert sell == [] and buy == list(range(99, 79, -1))  # 20 names, best first


def test_keeps_what_still_ranks_and_replaces_the_rest():
    rank = np.linspace(0.01, 1.0, 100)
    group = [f"I{j}" for j in range(100)]
    held = [99, 75, 70, 40, 5]        # ranks 1.00, 0.76, 0.71, 0.41, 0.06
    sell, buy = bk.decide(rank, held, group, n=5)
    assert sell == [40, 5] and buy == [98, 97]
    rank[75] = np.nan                 # left the list: sold
    assert 75 in bk.decide(rank, held, group, n=5)[0]


def test_no_industry_fills_the_book():
    """Eight banks at the top are one bet, not eight."""
    rank = np.linspace(0.01, 1.0, 100)
    group = ["Banks" if j >= 92 else f"I{j}" for j in range(100)]
    _, buy = bk.decide(rank, [], group)
    assert [j for j in buy if j >= 92] == [99, 98, 97] and len(buy) == 20
    # one already held counts towards the limit
    _, buy = bk.decide(rank, [92], group)
    assert [j for j in buy if j >= 92] == [99, 98]


def test_nothing_is_bought_below_the_line():
    """With too few stocks good enough, the rest stays in cash."""
    rank = np.array([0.95, 0.9, 0.7, 0.6, np.nan])
    sell, buy = bk.decide(rank, [], list("abcde"))
    assert buy == [0, 1]
    blocked = np.array([True, False, False, False, False])
    assert bk.decide(rank, [], list("abcde"), blocked=blocked)[1] == [1]
