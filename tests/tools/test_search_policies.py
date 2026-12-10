"""Step 8: search_policies, the local Knowledge Base."""

import inspect
import json

import pytest

from agent import cli
from agent.core.ports import ToolContext
from agent.core.tools.search_policies import MAX_QUERY, PolicyIndex, search_policies, split_passages


@pytest.fixture(scope="module")
def index():
    return PolicyIndex.load()


def ctx():
    return ToolContext(customer_id="C-1003", session_id="test")


def top_sources(index, query, k=2):
    return [r["source"] for r in search_policies(ctx(), index, query)["results"][:k]]


# The plan's gate: known questions return the right file in the top 2.
@pytest.mark.parametrize("question, source", [
    ("can I return a final sale item", "refund-policy.md"),
    ("the item arrived broken", "refund-policy.md"),
    ("my parcel is lost", "refund-policy.md"),
    ("is there a restocking fee", "refund-policy.md"),
    ("how long do refunds take", "faq.md"),
    ("do you price match", "faq.md"),
    ("can I talk to a person", "faq.md"),
    ("can I cancel my order", "faq.md"),
    ("do you ship to PO boxes", "shipping.md"),
    ("how much is white glove delivery", "shipping.md"),
    ("can I change my delivery address", "shipping.md"),
    ("is my lamp covered by warranty", "warranty.md"),
    ("my knife chipped after two years", "warranty.md"),
])
def test_known_questions_find_the_right_document(index, question, source):
    assert source in top_sources(index, question)


@pytest.mark.parametrize("question, section", [
    ("can I return a final sale item", "2. Items that cannot be returned"),
    ("my parcel is lost", "6. Lost parcels"),
    ("why does my refund need approval", "Why does my refund need approval?"),
])
def test_the_best_passage_is_the_right_section(index, question, section):
    assert search_policies(ctx(), index, question)["results"][0]["section"] == section


def test_results_cite_their_source(index):
    r = search_policies(ctx(), index, "final sale")
    assert r["found"] is True and "cite the source" in r["message"]
    first = r["results"][0]
    assert set(first) == {"source", "doc_id", "section", "text", "score"}
    assert first["doc_id"] == "KB-POL-001" and "Final Sale" in first["text"]
    assert len(r["results"]) <= 3
    json.dumps(r)  # plain JSON for the model


def test_nothing_matches_means_dont_guess(index):
    r = search_policies(ctx(), index, "what is the meaning of life")
    assert r["found"] is False and r["results"] == [] and "Don't guess" in r["message"]


@pytest.mark.parametrize("query", ["", "   ", None])
def test_an_empty_question(index, query):
    assert search_policies(ctx(), index, query)["found"] is False


def test_a_very_long_question_is_cut(index):
    r = search_policies(ctx(), index, "final sale " * 200)
    assert len(r["query"]) == MAX_QUERY and r["found"] is True


def test_the_model_only_sends_a_query():
    assert list(inspect.signature(search_policies).parameters) == ["ctx", "index", "query"]


# ---- splitting documents into passages ----------------------------------------------

def test_every_kb_file_gives_passages(index):
    assert {p.source for p in index.passages} == {"faq.md", "refund-policy.md", "shipping.md", "warranty.md"}
    assert all(p.text and p.section for p in index.passages)
    # Disclaimers and the H1 title are not passages.
    assert not any("fictional" in p.text.lower() and len(p.text) < 80 for p in index.passages)


def test_sections_faq_questions_and_whole_documents():
    doc = "---\ntitle: T\ndoc_id: D-1\n---\n# T\n*Fictional.*\n"
    assert [p.section for p in split_passages("a.md", doc + "## One\nx\n## Two\ny\n")] == ["One", "Two"]
    assert [p.section for p in split_passages("b.md", doc + "**Q1?**\nA1.\n\n**Q2?**\nA2.\n")] == ["Q1?", "Q2?"]
    [whole] = split_passages("c.md", doc + "- just a list\n- of things\n")
    assert (whole.section, whole.doc_id) == ("T", "D-1")
    [bare] = split_passages("d.md", "no front matter here\n")
    assert (bare.title, bare.doc_id) == ("d.md", "d.md")
    assert split_passages("e.md", doc + "## Empty\n\n") == []


def test_an_empty_kb_folder_is_an_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        PolicyIndex.load(tmp_path)


# ---- CLI ----------------------------------------------------------------------------

def test_cli_search_policies(capsys):
    assert cli.main(["tool", "search_policies", "--as", "C-1003", "--q", "can I return a final sale item"]) == 0
    r = json.loads(capsys.readouterr().out)
    assert r["results"][0]["source"] == "refund-policy.md"


def test_cli_search_policies_needs_a_question(capsys):
    assert cli.main(["tool", "search_policies", "--as", "C-1003"]) == 2
    assert "needs --q" in capsys.readouterr().err
