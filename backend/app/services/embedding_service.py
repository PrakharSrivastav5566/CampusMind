"""Local embedding service using Sentence Transformers (all-MiniLM-L6-v2)."""

from threading import Lock
from sentence_transformers import SentenceTransformer

from app.core.config import get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

_lock = Lock()
_model: SentenceTransformer | None = None


def _get_model() -> SentenceTransformer:
    global _model
    if _model is None:
        with _lock:
            if _model is None:
                settings = get_settings()
                logger.info("Loading local embedding model: %s", settings.embedding_model_name)
                _model = SentenceTransformer(settings.embedding_model_name, device="cpu")
    return _model


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Compute normalized 384-d embeddings locally without external API calls."""
    if not texts:
        return []
    model = _get_model()
    vectors = model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
    return [vec.tolist() for vec in vectors]


def embed_query(query: str) -> list[float]:
    """Compute normalized embedding for a single query string."""
    return embed_texts([query])[0]
