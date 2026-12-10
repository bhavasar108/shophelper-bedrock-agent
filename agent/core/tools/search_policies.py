"""search_policies: what the policy documents *say* (Phase 1, Step 8; SPEC section 5 and 6.4).

Model-visible argument: `query`. Everything else is ours:

    index = PolicyIndex.load()                       # once, at start-up
    search_policies(ctx, index, query="can I return a final sale item")

The local stand-in for the Bedrock Knowledge Base (Phase 2). The documents in
mock-data/kb/*.md are split into passages: one per "## " section, one per question in
the FAQ, or the whole document if it has neither. BM25 (agent/core/text_search.py)
ranks them. Each result names its file, doc_id and section, so the agent can cite it and
the grounding check (Step 15) can test the answer against it.

Knowledge Base vs AWS Context (agent/core/context_stub.py):
- search_policies: "what does the policy say about final-sale items?" -> a passage to quote.
- context_stub:    "what does final_sale mean in our data?" -> a definition and a calculation.
Neither decides anything: check_refund_eligibility and issue_refund enforce the rules.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent.core.data_loader import data_dir
from agent.core.ports import ToolContext
from agent.core.text_search import BM25

NAME = "search_policies"
TOP_K = 3
MAX_QUERY = 300

_FRONT_MATTER = re.compile(r"\A---\n(.*?)\n---\n", re.S)
_FAQ_QUESTION = re.compile(r"^\*\*(.+?)\*\*\s*$")
_DISCLAIMER = re.compile(r"^\*[^*].*\*$")  # *Fictional store, for demo use only.*


@dataclass(frozen=True)
class Passage:
    source: str     # file name, e.g. refund-policy.md
    doc_id: str     # from the front matter, e.g. KB-POL-001
    title: str
    section: str    # "2. Items that cannot be returned", or the FAQ question
    text: str


def _front_matter(text: str) -> tuple[dict[str, str], str]:
    m = _FRONT_MATTER.match(text)
    if not m:
        return {}, text
    meta = {}
    for line in m.group(1).splitlines():
        key, _, value = line.partition(":")
        meta[key.strip()] = value.strip()
    return meta, text[m.end():]


def _clean(lines: list[str]) -> str:
    kept = [ln for ln in lines if ln.strip() and not ln.startswith("# ") and not _DISCLAIMER.match(ln.strip())]
    return "\n".join(kept).strip()


def split_passages(name: str, text: str) -> list[Passage]:
    meta, body = _front_matter(text.replace("\r\n", "\n"))
    title, doc_id = meta.get("title", name), meta.get("doc_id", name)
    lines = body.splitlines()

    def make(section: str, chunk: list[str]) -> Passage | None:
        content = _clean(chunk)
        return Passage(name, doc_id, title, section, content) if content else None

    sections: list[tuple[str, list[str]]] = []
    if any(ln.startswith("## ") for ln in lines):
        for ln in lines:
            if ln.startswith("## "):
                sections.append((ln[3:].strip(), []))
            elif sections:
                sections[-1][1].append(ln)
    elif any(_FAQ_QUESTION.match(ln) for ln in lines):
        for ln in lines:
            q = _FAQ_QUESTION.match(ln)
            if q:
                sections.append((q.group(1), [ln]))
            elif sections:
                sections[-1][1].append(ln)
    else:
        sections.append((title, lines))
    return [p for p in (make(s, c) for s, c in sections) if p is not None]


class PolicyIndex:
    """The passages of every mock-data/kb/*.md file, ready to search."""

    def __init__(self, passages: list[Passage]) -> None:
        self.passages = passages
        # The section heading is indexed with the text: "Lost parcels" should find section 6.
        self._bm25 = BM25([f"{p.section}\n{p.text}" for p in passages])

    @classmethod
    def load(cls, directory: Path | None = None) -> PolicyIndex:
        kb = Path(directory) if directory else data_dir() / "kb"
        passages = []
        for path in sorted(kb.glob("*.md")):
            passages += split_passages(path.name, path.read_text(encoding="utf-8"))
        if not passages:
            raise FileNotFoundError(f"no policy passages found in {kb}")
        return cls(passages)

    def search(self, query: str, k: int = TOP_K) -> list[tuple[Passage, float]]:
        return [(self.passages[i], s) for i, s in self._bm25.top(query, k)]


def search_policies(ctx: ToolContext, index: PolicyIndex, query: str) -> dict[str, Any]:
    text = " ".join(str(query or "").split())
    if not text:
        return {"found": False, "results": [], "message": "Please say what you'd like to know about our policies."}
    if len(text) > MAX_QUERY:
        text = text[:MAX_QUERY]
    hits = index.search(text)
    if not hits:
        return {"found": False, "query": text, "results": [],
                "message": "No policy passage matches that. Don't guess: say so, and offer to connect "
                           "the customer with our team (escalate_to_human)."}
    return {
        "found": True,
        "query": text,
        "results": [{"source": p.source, "doc_id": p.doc_id, "section": p.section, "text": p.text,
                     "score": round(s, 2)} for p, s in hits],
        "message": "Answer only from these passages and cite the source and section.",
    }
