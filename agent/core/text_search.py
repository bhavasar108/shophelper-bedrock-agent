"""A tiny BM25 keyword search (Phase 1, Step 8). No libraries, no embeddings.

Used by search_policies (Knowledge Base passages) and the AWS Context stub (terms).
In Phase 2 the Bedrock Knowledge Base does this with vector search; locally, BM25 over
four short documents is plenty, and you can read every line of it.

BM25 in one paragraph: a passage scores higher when it contains the query's words,
more so for rare words (IDF: "final" appears in few passages, "the" in all of them),
with diminishing returns for repeating a word (k1), and a gentle penalty for long
passages (b), so a long section doesn't win just by having more words.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence

K1 = 1.5
B = 0.75

_WORD = re.compile(r"[a-z0-9]+(?:[.$][0-9]+)?")
_STOP = frozenset("""
a an and are as at be been but by can could do does for from had has have how i if in into is it its
me my no not of on or our so than that the their them then there these they this to too was we were
what when where which who why will with you your yours am any did get got im ive just let may might
""".split())


def stem(word: str) -> str:
    """A deliberately small stemmer: plurals and the common verb endings, so the forms of
    one word meet: return/returns/returned/returning, damage/damaged, ship/shipped/shipping,
    sale/sales, policy/policies. It doesn't need to give real words, only the same key."""
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    for suffix in ("ing", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            word = word[: -len(suffix)]
            if suffix in ("ing", "ed", "es") and len(word) >= 4 and word[-1] == word[-2] and word[-1] not in "aeiou":
                word = word[:-1]  # shipp -> ship, cancell -> cancel
            break
    if word.endswith("e") and len(word) > 3:
        word = word[:-1]  # damage -> damag, like damaged
    return word


def tokenize(text: str) -> list[str]:
    return [stem(w) for w in _WORD.findall(text.lower()) if w not in _STOP]


class BM25:
    """Score short documents against a query. Build once, query many times."""

    def __init__(self, documents: Sequence[str]) -> None:
        self._docs = [Counter(tokenize(d)) for d in documents]
        self._lengths = [sum(c.values()) for c in self._docs]
        self._avg = (sum(self._lengths) / len(self._lengths)) if self._docs else 0.0
        df: Counter[str] = Counter()
        for c in self._docs:
            df.update(c.keys())
        n = len(self._docs)
        # The "+1" form of IDF never goes negative, even for a word in every document.
        self._idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def scores(self, query: str) -> list[float]:
        terms = tokenize(query)
        out = []
        for counts, length in zip(self._docs, self._lengths):
            s = 0.0
            for t in terms:
                f = counts.get(t, 0)
                if f:
                    s += self._idf[t] * f * (K1 + 1) / (f + K1 * (1 - B + B * length / self._avg))
            out.append(s)
        return out

    def top(self, query: str, k: int) -> list[tuple[int, float]]:
        """(document index, score) for the k best matches with a score above zero, best first."""
        ranked = sorted(enumerate(self.scores(query)), key=lambda p: (-p[1], p[0]))
        return [(i, s) for i, s in ranked[:k] if s > 0]
