"""How well the knowledge search finds the articles that the tickets of the set need.

The whole message of the customer is the question, so this is the hardest case: an assistant
searches with a few chosen words and more than once. Cases that are held out are not used.
Measured on 2026-12-29: 32 of 34 in the top 5, 24 of 34 in first place. With exact words, before
word stems, it was 30 and 27.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, date, datetime
from pathlib import Path

from saf_adapter_sdk import CanonicalKnowledgeItem
from saf_core.knowledge.engine import KnowledgeEngine
from saf_core.models import AuthContext
from saf_storage_sqlite import init_db

from ticket_set.loader import load

NOW = datetime(2026, 12, 29, tzinfo=UTC)
TENANT = "measured"
AUTH = AuthContext(tenant_id=TENANT)


class FiveHits(KnowledgeEngine):
    max_hits = 5


def _engine(tmp_path: Path) -> KnowledgeEngine:
    engine = FiveHits(init_db(tmp_path / "kb.db", fs_type_detector=lambda _p: "ext4"))
    articles = [
        CanonicalKnowledgeItem(
            id=article.id,
            title=article.question,
            body=article.answer,
            source_type="article",
            visibility=article.visibility,
            status="active",
            language="en",
            source_updated_at=NOW,
            effective_from=date(2026, 1, 1),
        )
        for article in load().articles
    ]
    engine.sync(TENANT, articles)
    return engine


def _needed() -> list[tuple[str, set[str]]]:
    """The customer's message, and the articles that its investigation needs."""
    seen = [scenario for scenario in load().scenarios if not scenario.held_out]
    wanted: dict[tuple[str, str], set[str]] = defaultdict(set)
    for scenario in seen:
        for part in scenario.investigation:
            wanted[scenario.id, part.ticket] |= set(part.articles)
    tickets = [(wanted[s.id, t.key], t) for s in seen for t in s.tickets]
    return [(f"{t.subject}\n{t.body}", articles) for articles, t in tickets if articles]


def test_the_needed_articles_are_among_the_first_five(tmp_path: Path) -> None:
    engine, needed = _engine(tmp_path), _needed()
    top, first = 0, 0
    for question, wanted in needed:
        hits = engine.search_verified_knowledge(question, AUTH, "internal", NOW)
        ids = [hit.kb_id for hit in hits]
        top += len(wanted & set(ids))
        first += len(wanted & set(ids[:1]))
    total = sum(len(wanted) for _, wanted in needed)
    print(f"{total} needed, {top} in the top 5, {first} in first place")
    assert (len(needed), total) == (32, 34)
    assert top >= 32
    assert first >= 24


def test_an_error_code_finds_its_article_first(tmp_path: Path) -> None:
    hits = _engine(tmp_path).search_verified_knowledge("SYNC-206", AUTH, "internal", NOW)
    assert hits[0].kb_id == "it_sync_path_too_long"
