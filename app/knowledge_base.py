import json
import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class KnowledgeDocument(BaseModel):
    source_id: str = Field(pattern=r"^[a-z0-9-]+$")
    title: str = Field(min_length=1)
    url: str = Field(pattern=r"^https://")
    keywords: list[str] = Field(min_length=1)
    priority_terms: list[str] = Field(default_factory=list)
    guidance: str = Field(min_length=1)

    model_config = ConfigDict(frozen=True)


class KnowledgeBase:
    def __init__(self, documents: list[KnowledgeDocument]) -> None:
        source_ids = [document.source_id for document in documents]
        if len(source_ids) != len(set(source_ids)):
            raise ValueError("Knowledge source IDs must be unique")
        self._documents = documents

    @classmethod
    def from_file(cls, path: Path | None = None) -> "KnowledgeBase":
        knowledge_path = path or (
            Path(__file__).resolve().parents[1]
            / "data"
            / "troubleshooting_knowledge.json"
        )
        with knowledge_path.open(encoding="utf-8") as knowledge_file:
            data = json.load(knowledge_file)
        if not isinstance(data, list):
            raise ValueError("Troubleshooting knowledge must be a JSON array")
        return cls([KnowledgeDocument.model_validate(item) for item in data])

    def retrieve(self, query: str, limit: int = 3) -> list[KnowledgeDocument]:
        if limit < 1:
            raise ValueError("Knowledge retrieval limit must be positive")
        query_terms = _terms(query)
        if not query_terms:
            return []

        ranked: list[tuple[int, int, str, KnowledgeDocument]] = []
        for document in self._documents:
            keyword_terms = set().union(*(_terms(keyword) for keyword in document.keywords))
            priority_terms = set().union(
                *(_terms(term) for term in document.priority_terms)
            ) if document.priority_terms else set()
            priority_score = len(query_terms & priority_terms)
            score = len(query_terms & keyword_terms) + (3 * priority_score)
            if score >= 2:
                ranked.append((score, priority_score, document.source_id, document))

        if any(priority_score for _, priority_score, _, _ in ranked):
            ranked = [
                result for result in ranked if result[1] > 0
            ]
        ranked.sort(key=lambda result: (-result[0], result[2]))
        return [document for _, _, _, document in ranked[:limit]]


def _terms(text: str) -> set[str]:
    return {
        term[:-1] if len(term) > 4 and term.endswith("s") else term
        for term in re.findall(r"[a-z0-9_-]+", text.casefold())
    }
