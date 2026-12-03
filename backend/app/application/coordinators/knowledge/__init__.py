"""知识库协调者包：对外导入面与拆分前的 knowledge.py 一致。"""

from app.application.coordinators.knowledge._impl import (
    KnowledgeCoordinator,
    build_knowledge_coordinator,
)
from app.application.coordinators.knowledge._shared import (
    ALLOWED_CONTENT_TYPES,
    EXTENSION_CONTENT_TYPES,
    MAX_DOC_CHARS,
    SMALLTALK_ANSWER,
    TITLE_LENGTH,
    _doc_snapshot,
    _infer_content_type,
    _merge_details,
    _reference_facts,
    _seeded_sources,
    model_error_event,
)

__all__ = [
    "ALLOWED_CONTENT_TYPES",
    "MAX_DOC_CHARS",
    "KnowledgeCoordinator",
    "VECTOR_DIM",
    "build_knowledge_coordinator",
    "EXTENSION_CONTENT_TYPES",
    "SMALLTALK_ANSWER",
    "TITLE_LENGTH",
    "_doc_snapshot",
    "_infer_content_type",
    "_merge_details",
    "_reference_facts",
    "_seeded_sources",
    "model_error_event",
]
