"""The AWS Context stub: what a business term *means* in our data (Phase 1, Step 8; SPEC 6.4).

AWS Context is a graph of business terms, their calculations and their sources, queried
through MCP tools. There is no local emulator, so this module serves the same answers
from mock-data/context/terms.json:

    stub = ContextStub.load()
    stub.get_term("refund_window")        # one term, or None
    stub.search_terms("final sale")       # the best matches for a question
    stub.glossary_for_prompt()            # the short glossary preloaded into the system prompt

Two ways the model gets Context (SPEC 6.4):
1. Preload (push): glossary_for_prompt() goes into the system prompt at session start
   (Step 13), so "refund window" always means the same thing, at no lookup cost.
2. Search (pull): search_terms() becomes a tool for the uncommon questions.

Context *explains* a rule; it never decides one. Money math stays in the tools.
The terms file is hand-maintained, so tests/test_context_stub.py checks it against the
code: every rule_id is a real BR-*, and every parameter equals the constant in rules.py.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from agent.core.data_loader import data_dir
from agent.core.text_search import BM25

GLOSSARY_LIMIT = 2000  # characters: the glossary rides along in every prompt, so keep it short


class Term(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    definition: str
    calculation: str | None = None
    parameters: dict[str, Any] = {}
    values: dict[str, str] = {}
    sources: list[str]
    rule_ids: list[str]


def normalize_name(name: str) -> str:
    """'Refund window', 'refund-window' and 'REFUND_WINDOW' all mean refund_window."""
    return "_".join(str(name).strip().lower().replace("-", " ").replace("_", " ").split())


class ContextStub:
    def __init__(self, terms: list[Term]) -> None:
        names = [t.name for t in terms]
        duplicates = sorted({n for n in names if names.count(n) > 1})
        if duplicates:
            # A second term with the same name would silently replace the first in the dict
            # (and, before this check, shift every search result after it onto the wrong term).
            raise ValueError(f"duplicate term name(s) in terms.json: {', '.join(duplicates)}")
        self.terms = {t.name: t for t in terms}
        self._order = list(self.terms)
        # Search the name (as words) and the definition, in the same order as _order.
        self._bm25 = BM25([f"{t.name.replace('_', ' ')}\n{t.definition}" for t in self.terms.values()])

    @classmethod
    def load(cls, path: Path | None = None) -> ContextStub:
        p = Path(path) if path else data_dir() / "context" / "terms.json"
        raw = json.loads(p.read_text(encoding="utf-8"))
        return cls([Term.model_validate(t) for t in raw["terms"]])

    def get_term(self, name: str) -> dict[str, Any] | None:
        term = self.terms.get(normalize_name(name))
        return term.model_dump(exclude_defaults=True) if term else None

    def search_terms(self, query: str, k: int = 3) -> list[dict[str, Any]]:
        exact = self.get_term(query)
        hits = [self.terms[self._order[i]] for i, _ in self._bm25.top(str(query), k)]
        if exact:  # a term asked for by name comes first
            hits = [self.terms[exact["name"]]] + [t for t in hits if t.name != exact["name"]]
        return [t.model_dump(exclude_defaults=True) for t in hits[:k]]

    def glossary_for_prompt(self) -> str:
        lines = ["Business terms (from AWS Context; the tools enforce them, you explain them):"]
        for t in self.terms.values():
            rules = f" ({', '.join(t.rule_ids)})" if t.rule_ids else ""
            body = f"{', '.join(t.values)}." if t.values else t.definition
            lines.append(f"- {t.name}{rules}: {body}")
        return "\n".join(lines)
