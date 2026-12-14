"""Эмбеддинги через локальный LM Studio (OpenAI-совместимый /v1/embeddings).

Модель по умолчанию - bge-m3 (BAAI, мультиязычная, 1024 измерения): тексты
правил и запросы приходят на русском и английском. Загруженная в LM Studio
nomic-embed-text-v1.5 проверена 14.12.2026 и русский ранжирует плохо (запрос
«проверка полномочий перед обновлением» не нашел правило про AUTHORITY-CHECK,
косинусы сжаты в полосу 0.7± для всех карточек) - поэтому bge-m3 (GGUF Q8_0).

Кэш: context/embeddings_cache.json, ключ sha256(модель + '\\x00' + текст),
значения округлены до 6 знаков. Кэш делает мок-режим demo воспроизводимым без
запущенного LM Studio и убирает повторные вызовы при seed и поиске.

Вызов синхронный: поиск исполняется в рабочем потоке (asyncio.to_thread в
runtime.run_tool_async), event loop агента не блокируется.
"""
import hashlib
import json
import os
from pathlib import Path

import httpx

TOOL_DIR = Path(__file__).resolve().parent
HW4_ROOT = TOOL_DIR.parent
CACHE_PATH = HW4_ROOT / "context" / "embeddings_cache.json"

BASE_URL = os.environ.get("LMSTUDIO_BASE_URL", "http://127.0.0.1:1234")
EMBED_MODEL = os.environ.get("HW4_EMBED_MODEL", "text-embedding-bge-m3")

VECTOR_ROUND_DIGITS = 6  # округление в кэше: экономит ~60% размера без потери качества

_cache: dict | None = None
_dim: int | None = None


class EmbeddingError(RuntimeError):
    """Провайдер эмбеддингов недоступен или модель не та, что в кэше."""


def _key(model: str, text: str) -> str:
    return hashlib.sha256(f"{model}\x00{text}".encode("utf-8")).hexdigest()


def _load_cache() -> dict:
    global _cache
    if _cache is None:
        if CACHE_PATH.is_file():
            with open(CACHE_PATH, encoding="utf-8") as f:
                _cache = json.load(f)
        else:
            _cache = {"model": EMBED_MODEL, "dim": None, "vectors": {}}
    return _cache


def _save_cache(cache: dict) -> None:
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CACHE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    tmp.replace(CACHE_PATH)


def _request(texts: list[str]) -> list[list[float]]:
    """POST /v1/embeddings; понятная ошибка, если модели нет в LM Studio."""
    try:
        with httpx.Client(timeout=60) as client:
            resp = client.post(f"{BASE_URL}/v1/embeddings",
                               json={"input": texts, "model": EMBED_MODEL})
    except httpx.ConnectError as exc:
        raise EmbeddingError(
            f"LM Studio server is not reachable at {BASE_URL}: {exc}. "
            "Start it with 'lms server start' (or seed/run with the cache "
            "file context/embeddings_cache.json already in place)."
        ) from exc
    if resp.status_code == 404 or "not found" in resp.text.lower():
        raise EmbeddingError(
            f"embedding model '{EMBED_MODEL}' is not available in LM Studio "
            f"at {BASE_URL}. Download it (lms get or LM Studio UI, search "
            "'bge-m3') or set HW4_EMBED_MODEL to a loaded multilingual model."
        )
    resp.raise_for_status()
    data = resp.json()["data"]
    return [d["embedding"] for d in sorted(data, key=lambda x: x["index"])]


def dim() -> int:
    """Размерность векторов (известна после первого embed_texts)."""
    if _dim is None:
        cached_dim = _load_cache().get("dim")
        if cached_dim:
            return int(cached_dim)
        raise EmbeddingError("dimension is unknown until the first embed_texts call")
    return _dim


def cached_vector(text: str) -> list[float] | None:
    """Вектор из кэша без обращения к провайдеру (для JSON-backend)."""
    cache = _load_cache()
    if cache.get("model") != EMBED_MODEL:
        return None
    return cache["vectors"].get(_key(EMBED_MODEL, text))


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Векторы для списка текстов; отсутствующие в кэше запрашиваются пачкой."""
    global _dim
    cache = _load_cache()
    if cache.get("model") != EMBED_MODEL:
        # другая модель в старом кэше: начинаем новый, векторы несовместимы
        cache = {"model": EMBED_MODEL, "dim": None, "vectors": {}}
        _cache = cache

    missing = [t for t in texts if _key(EMBED_MODEL, t) not in cache["vectors"]]
    if missing:
        vectors = _request(missing)
        if _dim is None:
            _dim = len(vectors[0])
        if any(len(v) != _dim for v in vectors):
            raise EmbeddingError("provider returned vectors of inconsistent dimension")
        if cache.get("dim") not in (None, _dim):
            raise EmbeddingError(
                f"cached vectors have dim {cache['dim']}, provider returned {_dim}: "
                "the embedding model changed - delete context/embeddings_cache.json "
                "and re-run seed_graph.py")
        cache["dim"] = _dim
        for text, vec in zip(missing, vectors):
            cache["vectors"][_key(EMBED_MODEL, text)] = [
                round(v, VECTOR_ROUND_DIGITS) for v in vec]
        _save_cache(cache)

    return [cache["vectors"][_key(EMBED_MODEL, t)] for t in texts]
