"""English semantic embeddings and dynamic document category discovery."""

from app.core.clustering.embedding_provider import BGEEmbeddingProvider
from app.core.clustering.category_discovery import (
    build_document_representation,
    discover_batch_categories,
    load_batch_categories,
    merge_categories,
    rename_category,
    split_category,
)

__all__ = [
    "BGEEmbeddingProvider",
    "build_document_representation",
    "discover_batch_categories",
    "load_batch_categories",
    "merge_categories",
    "rename_category",
    "split_category",
]
