"""Эмбеддинги через локальный LM Studio (OpenAI-совместимый /v1/embeddings).

Модель по умолчанию - bge-m3 (BAAI, мультиязычная, 1024 измерения): тексты
правил и запросы приходят на русском и английском. Загруженная в LM Studio
nomic-embed-text-v1.5 проверена 14.12.2026 и русский ранжирует плохо (запрос
«проверка полномочий перед обновлением» не нашел правило про AUTHORITY-CHECK,
косинусы сжаты в полосу 0.7± для всех карточек) - поэтому bge-m3 (GGUF Q8_0).

Кэш разделен по назначению:
  * файл context/embeddings_cache.json - постоянный корпус: векторы карточек
    правил и фиксированных запросов демо. Пишет только seed_graph.py
    (embed_permanent), и файл содержит ровно этот набор. Поэтому мок-режим и
    JSON-стор работают без LM Studio, а поиск никогда не меняет файл в
    репозитории;
  * память процесса (LRU до MEMORY_CACHE_MAX) - векторы запросов, которые
    модель формулирует во время работы. На диск не пишется.
Доступ к обоим уровням - под блокировкой: сервер исполняет тулы в рабочих
потоках, которые могут идти параллельно.

Ошибки: EmbeddingError.transient - временный сбой (нет связи, таймаут, 5xx),
runtime ретраит; transient=False - конфигурация (модель не загружена, другая
размерность), не ретраится.

Вызов синхронный: поиск исполняется в рабочем потоке (asyncio.to_thread в
runtime.run_tool_async), event loop агента не блокируется.
"""
import hashlib
import json
import os
import threading
from collections import OrderedDict
from pathlib import Path

import httpx

TOOL_DIR = Path(__file__).resolve().parent
HW4_ROOT = TOOL_DIR.parent
CACHE_PATH = HW4_ROOT / "context" / "embeddings_cache.json"

BASE_URL = os.environ.get("LMSTUDIO_BASE_URL", "http://127.0.0.1:1234")
EMBED_MODEL = os.environ.get("HW4_EMBED_MODEL", "text-embedding-bge-m3")

VECTOR_ROUND_DIGITS = 6  # округление в кэше: экономит ~60% размера без потери качества
MEMORY_CACHE_MAX = 256   # векторов запросов в памяти процесса

_lock = threading.Lock()
_cache: dict | None = None                               # содержимое файла
_memory: OrderedDict[str, list[float]] = OrderedDict()   # векторы запросов
_dim: int | None = None
_client: httpx.Client | None = None                      # один HTTP-клиент на процесс


class EmbeddingError(RuntimeError):
    """Провайдер эмбеддингов недоступен или настроен неверно.

    transient=True - временный сбой: runtime ретраит вызов с backoff;
    transient=False - конфигурация: ретраи бессмысленны, нужна эскалация.
    """

    def __init__(self, message: str, transient: bool = False):
        super().__init__(message)
        self.transient = transient


def _key(model: str, text: str) -> str:
    return hashlib.sha256(f"{model}\x00{text}".encode("utf-8")).hexdigest()


def _load_cache() -> dict:
    """Постоянный корпус из файла. Файла нет или он записан другой моделью -
    пустой корпус: на диск при поиске не пишем, перезаписывает только seed."""
    global _cache
    if _cache is None:
        if CACHE_PATH.is_file():
            with open(CACHE_PATH, encoding="utf-8") as f:
                loaded = json.load(f)
            if loaded.get("model") == EMBED_MODEL:
                _cache = loaded
    if _cache is None:
        _cache = {"model": EMBED_MODEL, "dim": None, "vectors": {}}
    return _cache


def _save_cache(cache: dict) -> None:
    """Атомарная запись файла (вызывающий держит _lock)."""
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CACHE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    tmp.replace(CACHE_PATH)


def _http() -> httpx.Client:
    """Один HTTP-клиент на процесс (потокобезопасен). Создание клиента - это
    ~170 мс на подготовку SSL-контекста (замер 14.12.2026), хотя провайдер
    локальный; поиск обращается к нему на каждый новый запрос."""
    global _client
    with _lock:
        if _client is None:
            _client = httpx.Client(timeout=60)
        return _client


def _request(texts: list[str]) -> list[list[float]]:
    """POST /v1/embeddings с разбором сбоев по классам."""
    try:
        resp = _http().post(f"{BASE_URL}/v1/embeddings",
                            json={"input": texts, "model": EMBED_MODEL})
    except httpx.TimeoutException as exc:
        raise EmbeddingError(
            f"embedding request to {BASE_URL} timed out: {exc}.",
            transient=True) from exc
    except httpx.TransportError as exc:
        raise EmbeddingError(
            f"LM Studio server is not reachable at {BASE_URL}: {exc}. "
            "Start it with 'lms server start'.",
            transient=True) from exc
    if resp.status_code == 404 or "not found" in resp.text.lower():
        raise EmbeddingError(
            f"embedding model '{EMBED_MODEL}' is not available in LM Studio "
            f"at {BASE_URL}. Load it (lms load text-embedding-bge-m3) or set "
            "HW4_EMBED_MODEL to a loaded multilingual model and re-run "
            "seed_graph.py. The GGUF is downloaded by a direct Hugging Face "
            "link - see README (model download instructions).")
    if resp.status_code >= 500:
        raise EmbeddingError(
            f"LM Studio returned HTTP {resp.status_code} for /v1/embeddings.",
            transient=True)
    if resp.status_code >= 400:
        raise EmbeddingError(
            f"LM Studio returned HTTP {resp.status_code} for /v1/embeddings: "
            f"{resp.text[:200]}")
    try:
        data = resp.json()["data"]
        return [d["embedding"] for d in sorted(data, key=lambda x: x["index"])]
    except (ValueError, KeyError, TypeError, IndexError) as exc:
        raise EmbeddingError(
            f"unexpected /v1/embeddings response: {exc!r}") from exc


def _rounded(vec: list[float]) -> list[float]:
    return [round(v, VECTOR_ROUND_DIGITS) for v in vec]


def _check_dim(vectors: list[list[float]], known_dim) -> int:
    """Размерность векторов должна совпадать между собой и с уже известной."""
    dims = {len(v) for v in vectors}
    if len(dims) != 1:
        raise EmbeddingError("provider returned vectors of inconsistent dimension")
    dim = dims.pop()
    if known_dim and int(known_dim) != dim:
        raise EmbeddingError(
            f"cached vectors have dim {known_dim}, provider returned {dim}: "
            "the embedding model changed - delete context/embeddings_cache.json "
            "and re-run seed_graph.py")
    return dim


def dim() -> int:
    """Размерность векторов (известна из постоянного кэша или после первого запроса)."""
    with _lock:
        known = _dim or _load_cache().get("dim")
    if not known:
        raise EmbeddingError(
            "dimension is unknown until the first embedding request")
    return int(known)


def cached_vector(text: str) -> list[float] | None:
    """Вектор из постоянного корпуса (файл) без обращения к провайдеру."""
    with _lock:
        return _load_cache()["vectors"].get(_key(EMBED_MODEL, text))


def embed_permanent(texts: list[str]) -> list[list[float]]:
    """Для seed_graph.py: переданные тексты становятся единственным содержимым
    файла кэша. Уже закэшированные векторы переиспользуются, недостающие
    запрашиваются у провайдера; записи прошлых прогонов удаляются - файл
    определяется только данными seed, повторный запуск дает тот же файл.
    """
    global _cache, _dim
    if not texts:
        raise EmbeddingError("embed_permanent got an empty text list")
    keys = {t: _key(EMBED_MODEL, t) for t in texts}
    with _lock:
        corpus = _load_cache()["vectors"]
        vectors = {k: corpus[k] for k in keys.values() if k in corpus}
    missing = [t for t in texts if keys[t] not in vectors]
    if missing:
        fetched = _request(missing)
        known = len(next(iter(vectors.values()))) if vectors else None
        _check_dim(fetched, known)
        vectors.update({keys[t]: _rounded(v) for t, v in zip(missing, fetched)})
    result_dim = _check_dim(list(vectors.values()), None)
    with _lock:
        _cache = {"model": EMBED_MODEL, "dim": result_dim, "vectors": vectors}
        _dim = result_dim
        _save_cache(_cache)
    return [vectors[keys[t]] for t in texts]


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Векторы для поиска: постоянный корпус -> память процесса -> провайдер.

    На диск ничего не пишет: тул search_standards остается read-only.
    """
    global _dim
    out: dict[str, list[float]] = {}
    missing: list[str] = []
    with _lock:
        corpus = _load_cache()["vectors"]
        for t in texts:
            k = _key(EMBED_MODEL, t)
            if k in corpus:
                out[t] = corpus[k]
            elif k in _memory:
                _memory.move_to_end(k)
                out[t] = _memory[k]
            elif t not in missing:
                missing.append(t)
    if missing:
        fetched = _request(missing)
        with _lock:
            _dim = _check_dim(fetched, _dim or _load_cache().get("dim"))
            for t, vec in zip(missing, fetched):
                rounded = _rounded(vec)
                _memory[_key(EMBED_MODEL, t)] = rounded
                out[t] = rounded
            while len(_memory) > MEMORY_CACHE_MAX:
                _memory.popitem(last=False)
    return [out[t] for t in texts]
