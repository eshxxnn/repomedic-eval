"""Small statistics helpers, so every number on the scoreboard comes with honest uncertainty."""

from __future__ import annotations

import math
from collections import Counter


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float | None, float | None]:
    """95% Wilson score interval for k successes out of n. (None, None) when n == 0."""
    if n <= 0:
        return None, None
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return round(max(0.0, centre - half), 3), round(min(1.0, centre + half), 3)


def mcnemar_exact(b: int, c: int) -> float | None:
    """Two-sided exact McNemar p-value: b = items only A got right, c = items only B got right."""
    n = b + c
    if n == 0:
        return None
    k = min(b, c)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return round(min(1.0, 2 * tail), 4)


def cohen_kappa(pairs: list[tuple[str, str]]) -> float | None:
    """Chance-corrected agreement between two raters' labels."""
    n = len(pairs)
    if n == 0:
        return None
    po = sum(1 for a, b in pairs if a == b) / n
    ca, cb = Counter(a for a, _ in pairs), Counter(b for _, b in pairs)
    pe = sum(ca[x] * cb.get(x, 0) for x in ca) / (n * n)
    if pe >= 1:
        return 1.0 if po == 1 else 0.0
    return round((po - pe) / (1 - pe), 3)


def corrected_true_count(accepted: int, judged: int, false_accept_upper: float | None) -> float | None:
    """How many of `accepted` judge-credited items are really true, assuming judges accept false items at the
    (upper-bound) rate f and true items at most always: R = (A - f*N) / (1 - f), clamped to [0, A].
    None when the judges were never calibrated."""
    if false_accept_upper is None:
        return None
    if judged == 0:
        return 0.0
    if false_accept_upper >= 1:
        return 0.0
    r = (accepted - false_accept_upper * judged) / (1 - false_accept_upper)
    return round(max(0.0, min(float(accepted), r)), 2)
