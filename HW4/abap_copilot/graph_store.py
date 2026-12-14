"""Гибридная память: векторный поиск + обход связей в графе знаний (ДЗ урока 11).

Схема графа (каждый факт - единственный путь):
  (:Rule  {id, category, title, text, source, embedding})  - 12 карточек свода
  (:Area  {name})                                          - область знаний
  (:Example {rule, label: 'good'|'bad', description, code}) - пары сниппетов ABAP
  (Rule)-[:IN_AREA]->(Area)
  (Rule)-[:HAS_EXAMPLE]->(Example)
  (Rule)-[:RELATED_TO {why}]->(Rule)  - связь с обоснованием, обходится в обе стороны

Два backend'а за одним интерфейсом (паттерн «реальный/мок» из llm.py):
  Neo4jStore     - Neo4j 5 в Docker: векторный индекс + Cypher-обход (основной режим)
  JsonGraphStore - встроенный стор: кэш векторов + adjacency из graph_seed.json
                   (fallback без Docker, HW4_GRAPH=json)

Гибридный поиск (общий алгоритм _merge для обоих backend'ов):
  1. векторная стадия: kNN по embedding правила -> кандидаты с cosine-оценкой
     (ниже порога VECTOR_SIM_FLOOR считаются нерелевантными -> честное «не найдено»);
  2. графовая стадия: от топ-семян EXPAND_SEEDS один хоп RELATED_TO - сосед
     получает score = score(семя) * GRAPH_DECAY;
  3. слияние: правило, найденное обоими каналами, получает буст GRAPH_BONUS за
     каждую связь с векторным семенем (не более MAX_BONUS_EDGES); сортировка,
     top_k, provenance каждого правила (sources: vector|graph).

Выбор backend: HW4_GRAPH=auto|neo4j|json (auto = Neo4j, при недоступности json).
"""
import json
import os
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent
HW4_ROOT = TOOL_DIR.parent
STANDARDS_PATH = HW4_ROOT / "context" / "standards.json"
SEED_PATH = HW4_ROOT / "context" / "graph_seed.json"

# --- Параметры гибридного алгоритма ------------------------------------------
VECTOR_SEEDS = 6        # кандидатов запрашиваем у векторного индекса (до фильтров)
EXPAND_SEEDS = 3        # от скольких топ-семян делается обход RELATED_TO
VECTOR_SIM_FLOOR = 0.50  # ниже порога - правило нерелевантно запросу (честное «не найдено»)
GRAPH_DECAY = 0.6       # score правила, найденного только связью
GRAPH_BONUS = 0.03      # буст за каждую связь с векторным семенем
MAX_BONUS_EDGES = 2
MAX_RELATED_OUT = 4     # ограничение размера related[] в выдаче
MAX_EXAMPLES_OUT = 6    # ограничение размера examples[] в выдаче
EXAMPLES_PER_RULE = 2


class GraphStoreError(RuntimeError):
    """Графовое хранилище недоступно или не инициализировано."""


# --- Общие загрузчики данных ---------------------------------------------------
def load_rules() -> dict[str, dict]:
    """Карточки свода standards.json: id -> {id, category, title, text, source}."""
    with open(STANDARDS_PATH, encoding="utf-8") as f:
        rules = json.load(f)["rules"]
    return {r["id"]: r for r in rules}


def load_seed() -> dict:
    """graph_seed.json как есть: areas (name -> [rule_id]), related, examples."""
    with open(SEED_PATH, encoding="utf-8") as f:
        data = json.load(f)
    return {
        "areas": {a["name"]: a["rules"] for a in data["areas"]},
        "related": data["related"],
        "examples": data["examples"],
    }


def rule_embed_text(rule: dict) -> str:
    """Текст, который векторизуется для карточки правила (title + text)."""
    return f"{rule['title']}. {rule['text']}"


# --- Общий алгоритм слияния (используют оба backend'а) --------------------------
def _merge(vector_hits: list[tuple[str, float]],
           related_edges: list[tuple[str, str, str]],
           rules_meta: dict[str, dict],
           top_k: int) -> dict:
    """Слияние векторной и графовой стадий.

    vector_hits: [(rule_id, cosine)] после фильтров категории и порога, по убыванию.
    related_edges: канонические (from, to, why), задействованные на графовой стадии.
    Алгоритм порядок-независим: discovery-оценка правила считается по ЛУЧШЕМУ
    векторному семени среди его связей, а не по порядку обхода связей, -
    поэтому Neo4j (свой порядок traversal) и JSON (порядок seed-файла)
    дают идентичный результат. Карточки собираются из standards.json.
    """
    vector_scores = {rid: s for rid, s in vector_hits}
    scores = dict(vector_scores)
    sources: dict[str, set[str]] = {rid: {"vector"} for rid in vector_scores}

    # графовая стадия: у связи, один конец которой - векторное семя, второй
    # конец получает candidate = score(семя) * GRAPH_DECAY; берем максимум по семенам
    candidate: dict[str, float] = {}
    candidate_edges: dict[str, list[tuple[str, str, str]]] = {}
    used_edges: list[tuple[str, str, str]] = []
    for frm, to, why in related_edges:
        in_frm, in_to = frm in vector_scores, to in vector_scores
        if in_frm and in_to:
            used_edges.append((frm, to, why))  # связь подтверждена обоими концами
        elif in_frm or in_to:
            seed_id, new_id = (frm, to) if in_frm else (to, frm)
            cand = vector_scores[seed_id] * GRAPH_DECAY
            candidate[new_id] = max(candidate.get(new_id, 0.0), cand)
            candidate_edges.setdefault(new_id, []).append((frm, to, why))
            used_edges.append((frm, to, why))

    for new_id, cand in candidate.items():
        if new_id in vector_scores:
            # найден обоими каналами: буст за каждую связь с векторным семенем
            scores[new_id] = vector_scores[new_id] + GRAPH_BONUS * min(
                len(candidate_edges[new_id]), MAX_BONUS_EDGES)
            sources[new_id] = {"vector", "graph"}
        else:
            scores[new_id] = cand
            sources[new_id] = {"graph"}

    # сортировка с детерминированным тай-брейком по id (равные score - частый случай)
    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    final = [rid for rid, _ in ranked[:top_k]]

    rules_out = []
    for rid in final:
        card = rules_meta[rid]
        rules_out.append({
            "id": rid,
            "category": card["category"],
            "title": card["title"],
            "text": card["text"],
            "source": card["source"],
            "score": round(scores[rid], 3),
            "sources": sorted(sources[rid]),
        })

    final_set = set(final)
    related_out = sorted(
        ({"from": frm, "to": to, "why": why}
         for frm, to, why in used_edges
         if frm in final_set or to in final_set),
        key=lambda e: (e["from"], e["to"]),
    )[:MAX_RELATED_OUT]

    return {
        "rules": rules_out,
        "related": related_out,
    }


def _attach_examples(merged: dict, examples: list[dict]) -> list[dict]:
    """examples[] для найденных правил: до EXAMPLES_PER_RULE на правило,
    суммарно не более MAX_EXAMPLES_OUT (размер observation ограничен).
    Сортировка по (rule, label) - оба backend'а дают одинаковый порядок."""
    final_ids = {r["id"] for r in merged["rules"]}
    ordered = sorted(examples, key=lambda e: (e["rule"], e["label"]))
    picked = []
    per_rule: dict[str, int] = {}
    for ex in ordered:
        if ex["rule"] not in final_ids or len(picked) >= MAX_EXAMPLES_OUT:
            continue
        if per_rule.get(ex["rule"], 0) >= EXAMPLES_PER_RULE:
            continue
        per_rule[ex["rule"]] = per_rule.get(ex["rule"], 0) + 1
        picked.append({"rule": ex["rule"], "label": ex["label"],
                       "description": ex["description"], "code": ex["code"]})
    return picked


def _exact_cosine(hits: list[tuple[str, float]],
                  rules_meta: dict[str, dict],
                  query_vec: list[float]) -> list[tuple[str, float]]:
    """Точный косинус кандидатов индекса по кэшу векторов.

    score векторного индекса Neo4j для 'cosine' лежит в [0, 1] и не равен
    косинусу (эмпирически (cos+1)/2), а JsonGraphStore считает настоящий
    косинус - чтобы порог и слияние работали одинаково в обоих backend'ах,
    кандидатов (их VECTOR_SEEDS штук) пересчитываем точно по кэшу. Кэш -
    источник тех же векторов, что заливаются в базу при seed.
    """
    from embeddings import cached_vector

    q_norm = sum(a * a for a in query_vec) ** 0.5
    exact = []
    for rule_id, _index_score in hits:
        vec = cached_vector(rule_embed_text(rules_meta[rule_id]))
        if vec is None:
            continue  # карточки нет в кэше - пропустить (seed обязан был занести)
        v_norm = sum(b * b for b in vec) ** 0.5
        if not q_norm or not v_norm:
            continue
        exact.append((rule_id,
                      sum(a * b for a, b in zip(query_vec, vec)) / (q_norm * v_norm)))
    return exact


# --- Backend 1: Neo4j -----------------------------------------------------------
class Neo4jStore:
    """Neo4j 5: векторный индекс по свойству Rule.embedding + Cypher-обход связей.

    Векторный поиск и обход графа выполняются в одной базе - как «лексический
    граф + граф знаний» из лекции 11.
    """

    BACKEND_NAME = "neo4j"

    def __init__(self, uri: str, user: str, password: str):
        try:
            from neo4j import GraphDatabase
        except ImportError as exc:
            raise GraphStoreError(
                "package 'neo4j' is not installed (pip install -r requirements.txt)"
            ) from exc
        self._rules_meta = load_rules()
        self._seed = load_seed()
        self._GraphDatabase = GraphDatabase
        self._driver = GraphDatabase.driver(uri, auth=(user, password))
        self.fallback_reason = None

    def connect(self) -> None:
        try:
            self._driver.verify_connectivity()
        except Exception as exc:
            raise GraphStoreError(
                f"Neo4j is not reachable ({exc}). Start the container "
                "(docker start hw4-neo4j) or run with HW4_GRAPH=json."
            ) from exc

    def init_schema(self, dim: int) -> None:
        """Ограничение уникальности rule_id + векторный индекс нужной размерности."""
        # dim подставляется литералом: DDL OPTIONS не принимает параметры.
        # Проверка ints() ниже исключает инъекцию - dim приходит только из len(vector).
        dim = int(dim)
        with self._driver.session() as session:
            session.run(
                "CREATE CONSTRAINT rule_id IF NOT EXISTS "
                "FOR (r:Rule) REQUIRE r.id IS UNIQUE")
            session.run(
                f"CREATE VECTOR INDEX rule_vec IF NOT EXISTS "
                f"FOR (r:Rule) ON (r.embedding) "
                f"OPTIONS {{indexConfig: {{`vector.dimensions`: {dim}, "
                f"`vector.similarity_function`: 'cosine'}}}}")
            # если индекс уже существовал с другой размерностью - честная ошибка
            rec = session.run(
                "SHOW INDEXES YIELD name, options WHERE name = 'rule_vec' "
                "RETURN options").single()
            actual = (rec or {}).get("options", {}).get("indexConfig", {}).get("vector.dimensions")
            if actual is not None and int(actual) != dim:
                raise GraphStoreError(
                    f"vector index 'rule_vec' exists with dim {actual}, but embeddings "
                    f"have dim {dim}. Drop the index (DROP INDEX rule_vec) and re-seed.")

    def seed(self, rule_vectors: dict[str, list[float]]) -> None:
        """Идемпотентная загрузка: MERGE не создает дублей при повторном запуске."""
        rows = []
        for rid, card in self._rules_meta.items():
            rows.append({**card, "embedding": rule_vectors[rid]})
        with self._driver.session() as session:
            session.run(
                "UNWIND $rows AS row MERGE (r:Rule {id: row.id}) "
                "SET r.category = row.category, r.title = row.title, "
                "r.text = row.text, r.source = row.source, r.embedding = row.embedding",
                rows=rows)
            area_rows = [{"name": name, "rule": rid}
                         for name, rids in self._seed["areas"].items() for rid in rids]
            session.run(
                "UNWIND $rows AS row MERGE (a:Area {name: row.name}) "
                "WITH a, row MATCH (r:Rule {id: row.rule}) "
                "MERGE (r)-[:IN_AREA]->(a)", rows=area_rows)
            session.run(
                "UNWIND $rows AS row MATCH (a:Rule {id: row.from}), (b:Rule {id: row.to}) "
                "MERGE (a)-[rel:RELATED_TO]->(b) SET rel.why = row.why",
                rows=self._seed["related"])
            session.run(
                "UNWIND $rows AS row MERGE (e:Example {rule: row.rule, label: row.label}) "
                "SET e.description = row.description, e.code = row.code "
                "WITH e, row MATCH (r:Rule {id: row.rule}) "
                "MERGE (r)-[:HAS_EXAMPLE]->(e)", rows=self._seed["examples"])

    def hybrid_search(self, query_vec: list[float],
                      category: str | None = None, top_k: int = 3) -> dict:
        """kNN по векторному индексу -> обход RELATED_TO от семян -> общее слияние."""
        with self._driver.session() as session:
            hits = session.run(
                "CALL db.index.vector.queryNodes('rule_vec', $k, $vec) "
                "YIELD node, score RETURN node.id AS id, score",
                k=VECTOR_SEEDS, vec=query_vec).data()
        # точный косинус кандидатов по кэшу (score индекса - в его шкале, см. _exact_cosine)
        exact = _exact_cosine([(h["id"], h["score"]) for h in hits],
                              self._rules_meta, query_vec)
        vector_hits = [(rid, s) for rid, s in exact
                       if s >= VECTOR_SIM_FLOOR
                       and (category is None
                            or self._rules_meta[rid]["category"] == category)]
        seed_ids = [rid for rid, _ in vector_hits[:EXPAND_SEEDS]]

        related_edges: list[tuple[str, str, str]] = []
        if seed_ids:
            with self._driver.session() as session:
                rows = session.run(
                    "UNWIND $ids AS sid MATCH (s:Rule {id: sid})-[rel:RELATED_TO]-(r:Rule) "
                    "RETURN s.id AS a, r.id AS b, rel.why AS why",
                    ids=seed_ids).data()
            # каноническое направление связи - из graph_seed.json (обход шел в обе
            # стороны, одна и та же связь приходит на каждый конец - дедуп)
            canonical = {(e["from"], e["to"]): e for e in self._seed["related"]}
            seen: set[tuple[str, str]] = set()
            for row in rows:
                edge = canonical.get((row["a"], row["b"])) or \
                    canonical.get((row["b"], row["a"]))
                if edge and (edge["from"], edge["to"]) not in seen:
                    seen.add((edge["from"], edge["to"]))
                    related_edges.append((edge["from"], edge["to"], edge["why"]))

        merged = _merge(vector_hits, related_edges, self._rules_meta, top_k)
        merged["examples"] = _attach_examples(
            merged, self._query_examples([r["id"] for r in merged["rules"]]))
        return merged

    def _query_examples(self, rule_ids: list[str]) -> list[dict]:
        """Примеры из базы только для правил финальной выдачи."""
        if not rule_ids:
            return []
        with self._driver.session() as session:
            rows = session.run(
                "UNWIND $ids AS rid MATCH (r:Rule {id: rid})-[:HAS_EXAMPLE]->(e:Example) "
                "RETURN r.id AS rule, e.label AS label, "
                "e.description AS description, e.code AS code", ids=rule_ids).data()
        return rows

    def counts(self) -> dict:
        with self._driver.session() as session:
            rec = session.run(
                "MATCH (r:Rule) WITH count(r) AS rules "
                "MATCH (a:Area) WITH rules, count(a) AS areas "
                "MATCH (e:Example) WITH rules, areas, count(e) AS examples "
                "MATCH (:Rule)-[rel:RELATED_TO]->(:Rule) "
                "RETURN rules, areas, examples, count(rel) AS related").single()
        return dict(rec) if rec else {}

    def close(self) -> None:
        self._driver.close()


# --- Backend 2: встроенный JSON-стор --------------------------------------------
class JsonGraphStore:
    """Fallback без Docker: векторы из кэша, связи и примеры из graph_seed.json.

    Тот же интерфейс и тот же алгоритм слияния, что у Neo4jStore; отличие -
    векторы правил берутся из context/embeddings_cache.json (заполняется
    seed_graph.py), поэтому без seed поиск не стартует - это честная ошибка,
    а не молчаливый деградация.
    """

    BACKEND_NAME = "json"

    def __init__(self):
        from embeddings import cached_vector  # lazy: избегаем цикла импортов в seed

        self._rules_meta = load_rules()
        self._seed = load_seed()
        self._cached_vector = cached_vector
        self._vectors: dict[str, list[float]] = {}
        self.fallback_reason = None

    def connect(self) -> None:
        """Загрузка векторов правил из кэша (без обращений к LM Studio)."""
        for rid, card in self._rules_meta.items():
            vec = self._cached_vector(rule_embed_text(card))
            if vec is None:
                raise GraphStoreError(
                    f"no cached embedding for rule {rid}: run 'python -X utf8 "
                    "seed_graph.py' once with LM Studio running, then the JSON "
                    "backend works offline")
            self._vectors[rid] = vec

    def init_schema(self, dim: int) -> None:
        pass  # структура фиксирована graph_seed.json

    def seed(self, rule_vectors: dict[str, list[float]]) -> None:
        pass  # кэш векторов уже записан embeddings.embed_texts при seed

    def hybrid_search(self, query_vec: list[float],
                      category: str | None = None, top_k: int = 3) -> dict:
        import numpy as np

        ids = [rid for rid, card in self._rules_meta.items()
               if category is None or card["category"] == category]
        if ids:
            mat = np.array([self._vectors[rid] for rid in ids], dtype=np.float64)
            q = np.array(query_vec, dtype=np.float64)
            sims = (mat @ q) / (np.linalg.norm(mat, axis=1) * np.linalg.norm(q))
            vector_hits = [(rid, float(s)) for rid, s in zip(ids, sims)
                           if s >= VECTOR_SIM_FLOOR]
            vector_hits.sort(key=lambda pair: -pair[1])
        else:
            vector_hits = []
        vector_hits = vector_hits[:VECTOR_SEEDS]
        seed_ids = [rid for rid, _ in vector_hits[:EXPAND_SEEDS]]

        related_edges = []
        if seed_ids:
            seed_set = set(seed_ids)
            for edge in self._seed["related"]:
                if edge["from"] in seed_set or edge["to"] in seed_set:
                    related_edges.append((edge["from"], edge["to"], edge["why"]))

        merged = _merge(vector_hits, related_edges, self._rules_meta, top_k)
        merged["examples"] = _attach_examples(merged, self._seed["examples"])
        return merged

    def counts(self) -> dict:
        return {
            "rules": len(self._rules_meta),
            "areas": len(self._seed["areas"]),
            "examples": len(self._seed["examples"]),
            "related": len(self._seed["related"]),
        }

    def close(self) -> None:
        pass


# --- Фабрика backend'а -----------------------------------------------------------
def make_store():
    """HW4_GRAPH=auto|neo4j|json. auto: Neo4j, при недоступности - JSON с пометкой."""
    mode = os.environ.get("HW4_GRAPH", "auto").lower()
    if mode not in ("auto", "neo4j", "json"):
        raise GraphStoreError(
            f"HW4_GRAPH={mode!r} is invalid; use auto, neo4j or json")
    if mode in ("auto", "neo4j"):
        try:
            store = Neo4jStore(
                os.environ.get("HW4_NEO4J_URI", "bolt://127.0.0.1:7687"),
                os.environ.get("HW4_NEO4J_USER", "neo4j"),
                os.environ.get("HW4_NEO4J_PASS", "hw4pass2026"),
            )
            store.connect()
            return store
        except GraphStoreError:
            if mode == "neo4j":
                raise
    store = JsonGraphStore()
    store.connect()
    return store
