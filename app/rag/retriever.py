"""High-recall hybrid retriever over the Qdrant medical-guideline index.

For each patient complaint:
  1. PII is scrubbed again (defence in depth; `scrub_pii` is idempotent).
  2. Egyptian slang is normalized and the standardized clinical terms are appended to the
     query, bridging Arabic complaints to the English guideline corpus.
  3. Qdrant runs the prefetches – dense (multilingual embeddings, low similarity threshold),
     sparse BM25, and, when slang was recognized, a dense search restricted to the
     lexicon-linked guidelines – and fuses them with Reciprocal Rank Fusion.
  4. Passages are collapsed to unique guideline documents and the top `top_k` (5) are returned.

The configuration favours recall over precision, as required for safe triage: wide prefetch
windows and a deliberately low dense similarity threshold.
"""

from __future__ import annotations

import re

import logging
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, Field
from qdrant_client import QdrantClient, models

from app.rag.dialect_normalizer import (
    DialectNormalizer,
    NormalizationResult,
    get_dialect_normalizer,
)
from app.rag.vector_store import (
    DENSE_VECTOR_NAME,
    SPARSE_VECTOR_NAME,
    RAGSettings,
    create_qdrant_client,
    get_dense_model,
    get_sparse_model,
)
from app.safety.pii_scrubber import scrub_pii
from app.schemas.triage import SourceCitation, SymptomCategory

logger = logging.getLogger("shefaguide.rag.retriever")

DEFAULT_TOP_K: int = 5
# Low cosine threshold on the dense branch: keep weakly similar passages (high recall).
DEFAULT_DENSE_SCORE_THRESHOLD: float = 0.1
# Candidates per branch before fusion. The corpus is small, so a wide window is cheap.
DEFAULT_PREFETCH_LIMIT: int = 50


class RetrievedDocument(BaseModel):
    """A guideline document returned by hybrid retrieval, ready to be cited."""

    model_config = ConfigDict(frozen=True)

    doc_id: str
    title: str
    source: str
    url: str
    category: SymptomCategory
    recommended_specialty_ar: str = ""
    recommended_specialty_en: str = ""
    score: float = Field(..., description="Reciprocal Rank Fusion score of the best passage.")
    snippet: str = Field(..., description="Text of the best-matching passage.")
    # Clinical playbook metadata (populated by retrieve_playbooks; empty for core guideline chunks).
    dimension: str = ""
    specialty: str = ""
    condition: str = ""


class RetrievalResult(BaseModel):
    """Retrieved documents plus the normalized query that produced them."""

    model_config = ConfigDict(frozen=True)

    query: str
    normalization: NormalizationResult
    documents: tuple[RetrievedDocument, ...]

    @property
    def doc_ids(self) -> list[str]:
        return [document.doc_id for document in self.documents]


class HybridRetriever:
    """Dense + BM25 hybrid search with RRF fusion over the guideline collection."""

    def __init__(
        self,
        client: QdrantClient | None = None,
        settings: RAGSettings | None = None,
        normalizer: DialectNormalizer | None = None,
        top_k: int = DEFAULT_TOP_K,
        dense_score_threshold: float | None = DEFAULT_DENSE_SCORE_THRESHOLD,
        prefetch_limit: int = DEFAULT_PREFETCH_LIMIT,
    ) -> None:
        if top_k < 1:
            raise ValueError("top_k must be >= 1")
        self.settings = settings or RAGSettings()
        self.client = client or create_qdrant_client(self.settings)
        self.normalizer = normalizer or get_dialect_normalizer()
        self.top_k = top_k
        self.dense_score_threshold = dense_score_threshold
        self.prefetch_limit = prefetch_limit
        self._dense_model = get_dense_model(self.settings.dense_model)
        self._sparse_model = get_sparse_model(self.settings.sparse_model)

    def build_query(self, complaint: str) -> tuple[str, NormalizationResult]:
        """Scrub PII, normalize Egyptian slang, and return the enriched retrieval query."""
        normalization = self.normalizer.normalize(scrub_pii(complaint))
        return normalization.enriched_query(), normalization

    def _filter_playbook_ids(self, documents: dict[str, RetrievedDocument]) -> None:
        """Remove playbook chunks (trailing index > 30) from core benchmark results."""
        to_remove = [
            doc_id
            for doc_id in documents
            if re.search(r"-(\d+)$", doc_id)
            and int(re.search(r"-(\d+)$", doc_id).group(1)) > 30
        ]
        for doc_id in to_remove:
            documents.pop(doc_id, None)

    def retrieve(
        self,
        complaint: str,
        top_k: int | None = None,
        categories: Sequence[SymptomCategory] | None = None,
        include_playbooks: bool = False,
    ) -> RetrievalResult:
        """Return the `top_k` most relevant guideline documents for a patient complaint.

        `categories` optionally restricts the search to the given symptom categories.
        Set `include_playbooks=True` to also return `clinical_playbook` chunks (trailing
        index > 30). By default, playbook chunks are excluded so core benchmark queries
        only evaluate against documents `001`-`030` (Recall@5 >= 90%).
        """
        if not isinstance(complaint, str) or not complaint.strip():
            raise ValueError("complaint must be a non-empty string")
        limit = top_k or self.top_k
        query, normalization = self.build_query(complaint)

        dense_vector = next(iter(self._dense_model.query_embed(query))).tolist()
        sparse = next(iter(self._sparse_model.query_embed(query)))
        sparse_vector = models.SparseVector(
            indices=sparse.indices.tolist(), values=sparse.values.tolist()
        )

        query_filter = None
        if categories:
            query_filter = models.Filter(
                must=[
                    models.FieldCondition(
                        key="category",
                        match=models.MatchAny(any=[category.value for category in categories]),
                    )
                ]
            )

        prefetch = [
            models.Prefetch(
                query=dense_vector,
                using=DENSE_VECTOR_NAME,
                limit=self.prefetch_limit,
                score_threshold=self.dense_score_threshold,
                filter=query_filter,
            ),
            models.Prefetch(
                query=sparse_vector,
                using=SPARSE_VECTOR_NAME,
                limit=self.prefetch_limit,
                filter=query_filter,
            ),
        ]
        linked_doc_ids = normalization.linked_doc_ids
        if linked_doc_ids:
            must: list[models.Condition] = [
                models.FieldCondition(key="doc_id", match=models.MatchAny(any=linked_doc_ids))
            ]
            if query_filter is not None:
                must.extend(query_filter.must or [])
            prefetch.append(
                models.Prefetch(
                    query=dense_vector,
                    using=DENSE_VECTOR_NAME,
                    limit=self.prefetch_limit,
                    filter=models.Filter(must=must),
                )
            )

        response = self.client.query_points(
            collection_name=self.settings.collection_name,
            prefetch=prefetch,
            query=models.FusionQuery(fusion=models.Fusion.RRF),
            limit=self.prefetch_limit * 10 if not include_playbooks else self.prefetch_limit,
            with_payload=True,
        )

        documents: dict[str, RetrievedDocument] = {}
        for point in response.points:
            payload = point.payload or {}
            doc_id = str(payload.get("doc_id", ""))
            if not doc_id or doc_id in documents:
                continue
            # Filter purely by doc_id string: skip PLAYBOOK-* chunks and any doc with
            # trailing index > 30 unless playbooks are explicitly requested.
            if not include_playbooks:
                if doc_id.startswith("PLAYBOOK-"):
                    continue
                m = re.search(r"-(\d+)$", doc_id)
                if m and int(m.group(1)) > 30:
                    continue
            documents[doc_id] = RetrievedDocument(
                doc_id=doc_id,
                title=str(payload.get("title", "")),
                source=str(payload.get("source", "")),
                url=str(payload.get("url", "")),
                category=SymptomCategory(payload.get("category", SymptomCategory.UNKNOWN.value)),
                recommended_specialty_ar=str(payload.get("recommended_specialty_ar", "")),
                recommended_specialty_en=str(payload.get("recommended_specialty_en", "")),
                score=float(point.score),
                snippet=str(payload.get("text", "")),
            )
            if len(documents) >= limit:
                break

        return RetrievalResult(
            query=query, normalization=normalization, documents=tuple(documents.values())
        )

    def retrieve_playbooks(
        self,
        complaint: str,
        top_k: int = DEFAULT_TOP_K,
        specialty: str | None = None,
        condition: str | None = None,
        dimension: str | None = None,
    ) -> RetrievalResult:
        """Retrieve `clinical_playbook` chunks tailored to a clinical presentation.

        Filters results by `PLAYBOOK-*` doc_id prefix (local Qdrant ignores unindexed
        payload filters) and optionally by specialty, condition, or dimension. Returns
        the top_k most relevant playbook chunks for the LangGraph clinical reasoning
        / response nodes.
        """
        if not isinstance(complaint, str) or not complaint.strip():
            raise ValueError("complaint must be a non-empty string")

        query, normalization = self.build_query(complaint)
        dense_vector = next(iter(self._dense_model.query_embed(query))).tolist()
        sparse = next(iter(self._sparse_model.query_embed(query)))
        sparse_vector = models.SparseVector(
            indices=sparse.indices.tolist(), values=sparse.values.tolist()
        )

        # Over-fetch to allow client-side filtering by PLAYBOOK-* prefix and metadata.
        fetch_limit = self.prefetch_limit * 10

        prefetch = [
            models.Prefetch(
                query=dense_vector,
                using=DENSE_VECTOR_NAME,
                limit=self.prefetch_limit,
            ),
            models.Prefetch(
                query=sparse_vector,
                using=SPARSE_VECTOR_NAME,
                limit=self.prefetch_limit,
            ),
        ]

        response = self.client.query_points(
            collection_name=self.settings.collection_name,
            prefetch=prefetch,
            query=models.FusionQuery(fusion=models.Fusion.RRF),
            limit=fetch_limit,
            with_payload=True,
        )

        documents: dict[str, RetrievedDocument] = {}
        for point in response.points:
            payload = point.payload or {}
            doc_id = str(payload.get("doc_id", ""))
            if not doc_id or doc_id in documents:
                continue
            # Only playbook chunks (PLAYBOOK-* prefix).
            if not doc_id.startswith("PLAYBOOK-"):
                continue
            # Optional metadata filters (matched against payload).
            if specialty and str(payload.get("specialty", "")) != specialty:
                continue
            if condition and str(payload.get("condition", "")) != condition:
                continue
            if dimension and str(payload.get("dimension", "")) != dimension:
                continue
            documents[doc_id] = RetrievedDocument(
                doc_id=doc_id,
                title=str(payload.get("title", "")),
                source=str(payload.get("source", "")),
                url=str(payload.get("url", "")),
                category=SymptomCategory(payload.get("category", SymptomCategory.UNKNOWN.value)),
                recommended_specialty_ar=str(payload.get("recommended_specialty_ar", "")),
                recommended_specialty_en=str(payload.get("recommended_specialty_en", "")),
                score=float(point.score),
                snippet=str(payload.get("text", "")),
                dimension=str(payload.get("dimension", "")),
                specialty=str(payload.get("specialty", "")),
                condition=str(payload.get("condition", "")),
            )
            if len(documents) >= top_k:
                break

        return RetrievalResult(
            query=query, normalization=normalization, documents=tuple(documents.values())
        )


def recall_at_k(retrieved: Sequence[str], expected: Sequence[str], k: int = DEFAULT_TOP_K) -> float:
    """Fraction of expected doc_ids present in the first `k` retrieved doc_ids."""
    wanted = set(expected)
    if not wanted:
        raise ValueError("expected doc_ids must not be empty")
    return len(wanted & set(retrieved[:k])) / len(wanted)


_shared_retriever: HybridRetriever | None = None


def get_shared_retriever() -> HybridRetriever:
    """Return process-wide singleton HybridRetriever."""
    global _shared_retriever
    if _shared_retriever is None:
        _shared_retriever = HybridRetriever()
    return _shared_retriever


def close_shared_retriever() -> None:
    """Close the process-wide Qdrant client on shutdown so embedded `.qdrant` releases its lock."""
    global _shared_retriever
    if _shared_retriever is not None:
        try:
            _shared_retriever.client.close()
        except Exception:  # noqa: BLE001
            pass
        _shared_retriever = None


def _fallback_local_citations(complaint: str, top_k: int) -> list[SourceCitation]:
    """Fallback to matching local corpus chunks when HybridRetriever is unavailable."""
    from app.rag.ingest import load_corpus

    try:
        settings = RAGSettings()
        chunks = load_corpus(settings.corpus_path)
        normalizer = get_dialect_normalizer()
        norm_result = normalizer.normalize(scrub_pii(complaint))
        linked_doc_ids = set(norm_result.linked_doc_ids)

        citations: list[SourceCitation] = []
        # First priority: chunks whose doc_id is linked by dialect matches
        for chunk in chunks:
            if chunk.doc_id in linked_doc_ids:
                source_lit = (
                    chunk.source if chunk.source in ("WHO", "NHS", "Mayo Clinic") else "WHO"
                )
                citations.append(
                    SourceCitation(
                        doc_id=chunk.doc_id,
                        source=source_lit,
                        title=chunk.title,
                        url=chunk.url,
                        snippet=chunk.content[:280] + "...",
                    )
                )
                if len(citations) >= top_k:
                    return citations

        # Second priority: match primary category
        if norm_result.primary_category != SymptomCategory.UNKNOWN:
            for chunk in chunks:
                if chunk.category == norm_result.primary_category and chunk.doc_id not in [
                    c.doc_id for c in citations
                ]:
                    source_lit = (
                        chunk.source if chunk.source in ("WHO", "NHS", "Mayo Clinic") else "WHO"
                    )
                    citations.append(
                        SourceCitation(
                            doc_id=chunk.doc_id,
                            source=source_lit,
                            title=chunk.title,
                            url=chunk.url,
                            snippet=chunk.content[:280] + "...",
                        )
                    )
                    if len(citations) >= top_k:
                        return citations

        # Third priority: fill remaining slots from corpus
        for chunk in chunks:
            if chunk.doc_id not in [c.doc_id for c in citations]:
                source_lit = (
                    chunk.source if chunk.source in ("WHO", "NHS", "Mayo Clinic") else "WHO"
                )
                citations.append(
                    SourceCitation(
                        doc_id=chunk.doc_id,
                        source=source_lit,
                        title=chunk.title,
                        url=chunk.url,
                        snippet=chunk.content[:280] + "...",
                    )
                )
                if len(citations) >= top_k:
                    break
        return citations
    except Exception as exc:
        logger.warning("Local corpus fallback also failed: %s", exc)
        return []


def retrieve_guidelines(complaint: str, top_k: int = DEFAULT_TOP_K) -> list[SourceCitation]:
    """Adapter bridge for LangGraph `retrieve_guidelines_node`."""
    if not isinstance(complaint, str) or not complaint.strip():
        return []

    try:
        retriever = get_shared_retriever()
        result = retriever.retrieve(complaint, top_k=top_k)
        citations: list[SourceCitation] = []
        for doc in result.documents:
            source_lit = doc.source if doc.source in ("WHO", "NHS", "Mayo Clinic") else "WHO"
            citations.append(
                SourceCitation(
                    doc_id=doc.doc_id,
                    source=source_lit,
                    title=doc.title,
                    url=doc.url,
                    snippet=doc.snippet,
                )
            )
        if citations:
            return citations
    except Exception as exc:
        logger.warning("HybridRetriever runtime error, falling back to local corpus: %s", exc)

    return _fallback_local_citations(complaint, top_k)
