"""Step 8: the small BM25 search behind search_policies and the Context stub."""

import pytest

from agent.core.text_search import BM25, stem, tokenize


@pytest.mark.parametrize("forms", [
    "return returns returned returning",
    "damage damaged",
    "ship ships shipped shipping",
    "sale sales",
    "policy policies",
    "cancel cancelled cancelling",
    "address addresses",
    "box boxes",
    "refund refunds refunded",
])
def test_word_forms_meet(forms):
    assert len({stem(w) for w in forms.split()}) == 1


def test_tokenize_drops_stop_words_and_keeps_money():
    assert tokenize("Can I return a $200.00 item?") == ["return", "200.00", "item"]


def test_rare_words_count_more():
    bm = BM25(["the lamp is final sale", "the lamp is blue", "the lamp is red"])
    scores = bm.scores("final lamp")
    assert scores[0] > scores[1] == scores[2] > 0


def test_top_skips_zero_scores_and_breaks_ties_by_order():
    bm = BM25(["apple pie", "banana bread", "apple tart"])
    assert [i for i, _ in bm.top("apple", 5)] == [0, 2]
    assert bm.top("kiwi", 5) == []


def test_an_empty_index_finds_nothing():
    assert BM25([]).top("anything", 3) == []
