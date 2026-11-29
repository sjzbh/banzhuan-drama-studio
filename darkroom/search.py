"""Local hybrid retrieval: BM25 + hashed character vector + facet filters.

No model download and no network call are needed.  For a local prompt library
of tens of thousands of entries this is fast, deterministic, and private.  The
same index can serve the UI's quick search, related-reference (RAG) drawer and
the public context-pack endpoint.
"""

from __future__ import annotations

import hashlib
import math
import re
import threading
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Iterable

from .store import ImageAsset, Library, Prompt, VideoAsset

VECTOR_SIZE = 256
BM25_K1 = 1.35
BM25_B = 0.72

STOPWORDS = {
    "a", "an", "the", "and", "or", "of", "to", "in", "on", "at", "for", "with",
    "is", "are", "was", "were", "be", "been", "this", "that", "it", "as", "by",
    "一位", "一个", "画面", "可以", "以及", "的", "了", "在", "是", "和", "与", "也",
}

LATIN_RE = re.compile(r"[a-z0-9]+(?:[-'][a-z0-9]+)*")
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")


def normalize_text(value: str) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).lower()


def tokenize_text(text: str) -> list[str]:
    """Tokenize Chinese into unigrams+bigrams and Latin into light stems."""
    normalized = normalize_text(text)
    tokens: list[str] = []
    for word in LATIN_RE.findall(normalized):
        if word in STOPWORDS or len(word) == 1 and not word.isdigit():
            continue
        tokens.append(f"w:{word}")
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            tokens.append(f"w:{word[:-1]}")
    for run in CJK_RE.findall(normalized):
        for char in run:
            if char not in STOPWORDS:
                tokens.append(f"z:{char}")
        for index in range(len(run) - 1):
            pair = run[index : index + 2]
            if pair not in STOPWORDS:
                tokens.append(f"z:{pair}")
    for number in re.findall(r"\b\d{1,4}\b", normalized):
        tokens.append(f"n:{number}")
    return tokens


def compact_text(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", normalize_text(text), flags=re.UNICODE)


def _hash_feature(token: str) -> tuple[int, float]:
    digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
    number = int.from_bytes(digest, "little")
    sign = 1.0 if (number >> 63) & 1 else -1.0
    return number % VECTOR_SIZE, sign


def _vectorize(token_counts: Counter[str]) -> list[float]:
    vector = [0.0] * VECTOR_SIZE
    for token, count in token_counts.items():
        index, sign = _hash_feature(token)
        vector[index] += sign * (1.0 + math.log1p(max(0, count)))
    length = math.sqrt(sum(value * value for value in vector))
    if length:
        vector = [value / length for value in vector]
    return vector


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


@dataclass
class SearchDoc:
    id: str
    seq: int
    title: str
    subtitle: str
    text: str
    tags: list[str]
    categories: dict[str, list[str]]
    favorite: bool = False
    created: str = ""
    updated: str = ""
    has_image: bool = False
    has_video: bool = False
    extra: dict[str, Any] = field(default_factory=dict)
    term_counts: Counter[str] = field(default_factory=Counter)
    vector: list[float] = field(default_factory=list)
    length: int = 0

    def add_terms(self, text: str, weight: float) -> None:
        for token in tokenize_text(text):
            self.term_counts[token] += weight

    def finalize(self) -> None:
        self.length = int(sum(self.term_counts.values()))
        self.vector = _vectorize(self.term_counts)

    @property
    def compact_title(self) -> str:
        return compact_text(self.title)


@dataclass
class Collection:
    docs: list[SearchDoc]
    df: Counter[str]
    avg_length: float


def _build_collection(docs: list[SearchDoc]) -> Collection:
    df: Counter[str] = Counter()
    for doc in docs:
        doc.finalize()
        df.update(doc.term_counts.keys())
    avg_length = (sum(doc.length for doc in docs) / len(docs)) if docs else 0.0
    return Collection(docs=docs, df=df, avg_length=avg_length or 1.0)


class SearchService:
    def __init__(self, library: Library) -> None:
        self.library = library
        self.lock = threading.RLock()
        self._signature: tuple[Any, ...] | None = None
        self._prompt_collection: Collection | None = None
        self._image_collection: Collection | None = None
        self._prompts: dict[str, Prompt] = {}
        self._images: dict[str, ImageAsset] = {}
        self._videos: dict[str, VideoAsset] = {}
        self._alias_entries: list[tuple[str, str, str, str]] = []  # dimension, value, alias, key
        self._last_build_ms = 0.0

    # ------------------------------------------------------------------
    # cache + index construction
    # ------------------------------------------------------------------
    def _signature_for(self) -> tuple[Any, ...]:
        prompts, images, videos = self.library.prompt_snapshot()
        taxonomy = self.library.taxonomy_with_usage()
        return (
            tuple(
                (
                    p.id, p.updated, p.title, tuple(p.image_ids), p.favorite, tuple(p.tags),
                    hash(p.prompt), hash(p.negative), hash(p.notes), repr(p.categories), p.source,
                )
                for p in prompts
            ),
            tuple(
                (
                    i.id, i.updated, i.title, i.prompt_id, tuple(i.video_ids), i.favorite,
                    tuple(i.tags), repr(i.categories), i.source, i.model,
                )
                for i in images.values()
            ),
            tuple((v.id, v.file) for v in videos.values()),
            repr(taxonomy),
        )

    def _ensure(self) -> None:
        signature = self._signature_for()
        if signature == self._signature and self._prompt_collection is not None:
            return
        started = time.perf_counter()
        prompts, images, videos = self.library.prompt_snapshot()
        taxonomy = self.library.taxonomy_with_usage()
        prompt_by_id = {prompt.id: prompt for prompt in prompts}
        prompt_docs = [self._doc_from_prompt(prompt, images, videos) for prompt in prompts]
        image_docs = [self._doc_from_image(image, prompt_by_id, videos) for image in images.values()]
        prompt_collection = _build_collection(prompt_docs)
        image_collection = _build_collection(image_docs)
        aliases: list[tuple[str, str, str, str]] = []
        for dimension in taxonomy.get("dimensions", []):
            for value in dimension.get("values", []):
                name = str(value["name"])
                candidates = {name, *[str(alias) for alias in value.get("aliases", [])]}
                for alias in candidates:
                    if alias:
                        aliases.append((dimension["name"], name, alias, compact_text(alias)))
        with self.lock:
            self._signature = signature
            self._prompt_collection = prompt_collection
            self._image_collection = image_collection
            self._prompts = {item.id: item for item in prompts}
            self._images = {item.id: item for item in images.values()}
            self._videos = {item.id: item for item in videos.values()}
            self._alias_entries = aliases
            self._last_build_ms = round((time.perf_counter() - started) * 1000, 2)

    def _doc_from_prompt(
        self, prompt: Prompt, images: dict[str, ImageAsset], videos: dict[str, VideoAsset]
    ) -> SearchDoc:
        doc = SearchDoc(
            id=prompt.id,
            seq=prompt.seq,
            title=prompt.title,
            subtitle="",
            text=prompt.prompt,
            tags=list(prompt.tags),
            categories=prompt.categories,
            favorite=prompt.favorite,
            created=prompt.created,
            updated=prompt.updated,
            has_image=bool(prompt.image_ids),
            has_video=any(
                image_id in images and bool(images[image_id].video_ids) for image_id in prompt.image_ids
            ),
            extra={"kind": "prompt"},
        )
        doc.add_terms(prompt.title, 3.6)
        doc.add_terms(" ".join(prompt.tags), 2.3)
        doc.add_terms(prompt.source, 0.35)
        for dimension, values in prompt.categories.items():
            doc.add_terms(dimension, 1.2)
            for value in values:
                doc.add_terms(value, 2.6)
                doc.term_counts[f"cat|{dimension}|{value}"] += 3.2
        doc.add_terms(prompt.prompt, 1.0)
        doc.add_terms(prompt.negative, 0.22)
        doc.add_terms(prompt.notes, 0.55)
        return doc

    def _doc_from_image(
        self, image: ImageAsset, prompts: dict[str, Prompt], videos: dict[str, VideoAsset]
    ) -> SearchDoc:
        prompt = prompts.get(image.prompt_id or "")
        prompt_title = prompt.title if prompt else ""
        prompt_text = prompt.prompt if prompt else ""
        doc = SearchDoc(
            id=image.id,
            seq=image.seq,
            title=image.title,
            subtitle=prompt_title,
            text=prompt_text,
            tags=list(image.tags),
            categories=image.categories,
            favorite=image.favorite,
            created=image.created,
            updated=image.updated,
            has_image=True,
            has_video=bool(image.video_ids),
            extra={
                "kind": "image",
                "promptId": image.prompt_id,
                "source": image.source,
                "model": image.model,
                "width": image.width,
                "height": image.height,
            },
        )
        doc.add_terms(image.title, 3.3)
        doc.add_terms(prompt_title, 2.6)
        doc.add_terms(" ".join(image.tags), 2.3)
        doc.add_terms(image.model, 0.4)
        doc.add_terms(image.original_name, 0.3)
        for dimension, values in image.categories.items():
            doc.add_terms(dimension, 1.2)
            for value in values:
                doc.add_terms(value, 2.6)
                doc.term_counts[f"cat|{dimension}|{value}"] += 3.2
        doc.add_terms(prompt_text, 0.9)
        doc.add_terms(prompt.negative if prompt else "", 0.18)
        doc.add_terms(prompt.notes if prompt else "", 0.35)
        return doc

    # ------------------------------------------------------------------
    # query processing / scoring
    # ------------------------------------------------------------------
    def _query_info(self, query: str) -> tuple[Counter[str], list[tuple[str, str]]]:
        tokens: Counter[str] = Counter()
        for token in tokenize_text(query):
            tokens[token] += 1.0
        normalized_query = normalize_text(query)
        compact_query = compact_text(query)
        category_hits: list[tuple[str, str]] = []
        for dimension, value, alias, alias_key in self._alias_entries:
            if not alias_key:
                continue
            if alias_key in compact_query or (
                " " in alias and normalize_text(alias) in normalized_query
            ):
                if (dimension, value) not in category_hits:
                    category_hits.append((dimension, value))
                tokens[f"cat|{dimension}|{value}"] += 2.6
                for token in tokenize_text(value):
                    tokens[token] += 0.55
        return tokens, category_hits

    @staticmethod
    def _contains_category(doc: SearchDoc, dimension: str, value: str) -> bool:
        return value in doc.categories.get(dimension, [])

    def _passes(
        self,
        doc: SearchDoc,
        category_filters: list[tuple[str, str]],
        *,
        favorite_only: bool = False,
        has_image: bool = False,
        has_video: bool = False,
        exclude_dimension: str | None = None,
    ) -> bool:
        if favorite_only and not doc.favorite:
            return False
        if has_image and not doc.has_image:
            return False
        if has_video and not doc.has_video:
            return False
        grouped: dict[str, set[str]] = {}
        for dimension, value in category_filters:
            if dimension == exclude_dimension:
                continue
            grouped.setdefault(dimension, set()).add(value)
        for dimension, values in grouped.items():
            if not set(doc.categories.get(dimension, [])) & values:
                return False
        return True

    def _rank(
        self,
        collection: Collection,
        query: str,
        category_hits: list[tuple[str, str]],
        *,
        favorite_only: bool = False,
        has_image: bool = False,
        has_video: bool = False,
    ) -> list[tuple[SearchDoc, float, list[str]]]:
        query = query.strip()
        if not query:
            docs = [
                doc
                for doc in collection.docs
                if self._passes(
                    doc, [], favorite_only=favorite_only, has_image=has_image, has_video=has_video
                )
            ]
            return [(doc, 0.0, []) for doc in docs]
        query_tokens, expanded_hits = self._query_info(query)
        expanded_hits = category_hits or expanded_hits
        ranked: list[tuple[SearchDoc, float, list[str]]] = []
        total_docs = max(1, len(collection.docs))
        compact_query = compact_text(query)
        query_vector = self._query_vector(query_tokens)
        for doc in collection.docs:
            if not self._passes(
                doc, [], favorite_only=favorite_only, has_image=has_image, has_video=has_video
            ):
                continue
            bm25 = 0.0
            for token, query_weight in query_tokens.items():
                tf = doc.term_counts.get(token, 0.0)
                if tf <= 0:
                    continue
                df = collection.df.get(token, 0)
                idf = math.log(1.0 + (total_docs - df + 0.5) / (df + 0.5))
                denominator = tf + BM25_K1 * (1.0 - BM25_B + BM25_B * doc.length / collection.avg_length)
                bm25 += idf * (tf * (BM25_K1 + 1.0) / max(1e-9, denominator)) * query_weight
            vector_score = max(0.0, _cosine(doc.vector, query_vector))
            if bm25 <= 0 and vector_score <= 0.012:
                continue
            bonus = 0.0
            if compact_query and compact_query in doc.compact_title:
                bonus += 4.0
            compact_body = compact_text(doc.text)
            if compact_query and compact_query in compact_body:
                bonus += 1.4
            doc_category_hits = [
                value
                for dimension, value in expanded_hits
                if self._contains_category(doc, dimension, value)
            ]
            bonus += 1.15 * len(set(doc_category_hits))
            matches: list[str] = []
            for value in doc_category_hits:
                if value not in matches:
                    matches.append(value)
            for tag in doc.tags:
                tag_key = compact_text(tag)
                if tag_key and (tag_key in compact_query or compact_query in tag_key):
                    if tag not in matches:
                        matches.append(tag)
            if doc.subtitle and compact_query and compact_query in compact_text(doc.subtitle):
                if doc.subtitle not in matches:
                    matches.append(doc.subtitle)
            for word in re.split(r"[\s,，、;；]+", query):
                word = word.strip()
                if len(word) >= 2 and (normalize_text(word) in normalize_text(doc.title)):
                    if word not in matches:
                        matches.append(word)
            score = bm25 + vector_score * 1.8 + bonus
            ranked.append((doc, score, matches[:4]))
        ranked.sort(key=lambda item: (-item[1], item[0].seq))
        return ranked

    def _query_vector(self, tokens: Counter[str]) -> list[float]:
        return _vectorize(tokens)

    # ------------------------------------------------------------------
    # response shaping
    # ------------------------------------------------------------------
    def _facet_data(
        self,
        all_matched: list[SearchDoc],
        category_filters: list[tuple[str, str]],
        *,
        favorite_only: bool,
        has_image: bool,
        has_video: bool,
    ) -> list[dict[str, Any]]:
        taxonomy = self.library.taxonomy_with_usage()
        facets = []
        for dimension in taxonomy.get("dimensions", []):
            name = dimension["name"]
            counts: Counter[str] = Counter()
            for doc in all_matched:
                if not self._passes(
                    doc,
                    category_filters,
                    favorite_only=favorite_only,
                    has_image=has_image,
                    has_video=has_video,
                    exclude_dimension=name,
                ):
                    continue
                for value in doc.categories.get(name, []):
                    counts[value] += 1
            values = [{"value": item["name"], "count": counts.get(item["name"], 0)} for item in dimension["values"]]
            known = {item["name"] for item in dimension["values"]}
            for value, count in sorted(counts.items()):
                if value not in known:
                    values.append({"value": value, "count": count})
            facets.append({"id": dimension["id"], "name": name, "hint": dimension.get("hint", ""), "values": values})
        return facets

    def _summary(self, doc: SearchDoc, score: float, matches: list[str]) -> dict[str, Any]:
        if doc.extra.get("kind") == "prompt":
            prompt = self._prompts.get(doc.id)
            data = prompt.summary(self._images) if prompt else {}
        else:
            image = self._images.get(doc.id)
            data = image.to_summary(self._videos) if image else {}
            data["promptTitle"] = self._prompts.get(doc.extra.get("promptId") or "").title if doc.extra.get("promptId") in self._prompts else ""
        data["score"] = round(score, 4)
        data["matches"] = matches
        return data

    def _search(
        self,
        collection: Collection,
        *,
        query: str,
        filters: Iterable[str],
        sort: str,
        limit: int,
        offset: int,
        favorite_only: bool,
        has_image: bool,
        has_video: bool,
        kind: str,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        category_filters = parse_filters(filters)
        query_tokens, category_hits = self._query_info(query) if query.strip() else (Counter(), [])
        ranked = self._rank(
            collection,
            query,
            category_hits,
            favorite_only=favorite_only,
            has_image=has_image,
            has_video=has_video,
        )
        if query.strip() and ranked:
            # A single shared Chinese character can make every document look
            # "matched" to a lexical index.  Keep the result set honest by
            # applying an adaptive relevance floor relative to the best hit.
            cutoff = max(1.8, ranked[0][1] * 0.14)
            ranked = [item for item in ranked if item[1] >= cutoff]
        all_matched = [item[0] for item in ranked]
        filtered = [
            item
            for item in ranked
            if self._passes(
                item[0],
                category_filters,
                favorite_only=favorite_only,
                has_image=has_image,
                has_video=has_video,
            )
        ]
        if query.strip() and sort == "relevance":
            pass
        elif sort == "newest":
            filtered.sort(key=lambda item: (item[0].created, item[0].seq), reverse=True)
        elif sort == "updated":
            filtered.sort(key=lambda item: (item[0].updated, item[0].seq), reverse=True)
        else:
            filtered.sort(key=lambda item: item[0].seq)
        if not query.strip() and sort == "relevance":
            filtered.sort(key=lambda item: item[0].seq)
        total = len(filtered)
        page = filtered[offset : offset + limit]
        items = [self._summary(doc, score, matches) for doc, score, matches in page]
        facets = self._facet_data(
            all_matched,
            category_filters,
            favorite_only=favorite_only,
            has_image=has_image,
            has_video=has_video,
        )
        return {
            "kind": kind,
            "query": query,
            "mode": "hybrid" if query.strip() else "browse",
            "items": items,
            "total": total,
            "limit": limit,
            "offset": offset,
            "facets": facets,
            "activeFilters": [f"{dimension}:{value}" for dimension, value in category_filters],
            "tookMs": round((time.perf_counter() - started) * 1000, 2),
            "index": {
                "docs": len(collection.docs),
                "buildMs": self._last_build_ms,
            },
        }

    def search_prompts(
        self,
        query: str = "",
        filters: Iterable[str] = (),
        sort: str = "relevance",
        limit: int = 80,
        offset: int = 0,
        favorite_only: bool = False,
        has_image: bool = False,
    ) -> dict[str, Any]:
        self._ensure()
        with self.lock:
            assert self._prompt_collection is not None
            return self._search(
                self._prompt_collection,
                query=query,
                filters=filters,
                sort=sort,
                limit=limit,
                offset=offset,
                favorite_only=favorite_only,
                has_image=has_image,
                has_video=False,
                kind="prompt",
            )

    def search_images(
        self,
        query: str = "",
        filters: Iterable[str] = (),
        sort: str = "newest",
        limit: int = 80,
        offset: int = 0,
        favorite_only: bool = False,
        has_video: bool = False,
    ) -> dict[str, Any]:
        self._ensure()
        with self.lock:
            assert self._image_collection is not None
            return self._search(
                self._image_collection,
                query=query,
                filters=filters,
                sort=sort,
                limit=limit,
                offset=offset,
                favorite_only=favorite_only,
                has_image=False,
                has_video=has_video,
                kind="image",
            )

    def related_prompts(self, prompt_id: str, limit: int = 5) -> dict[str, Any]:
        self._ensure()
        with self.lock:
            assert self._prompt_collection is not None
            prompt = self._prompts.get(prompt_id)
            if not prompt:
                raise KeyError("提示词不存在")
            query = " ".join(
                [
                    prompt.title,
                    " ".join(prompt.tags),
                    " ".join(value for values in prompt.categories.values() for value in values),
                    prompt.prompt[:260],
                ]
            )
            docs = [doc for doc in self._prompt_collection.docs if doc.id != prompt_id]
            temp_collection = Collection(
                docs=docs,
                df=self._prompt_collection.df,
                avg_length=self._prompt_collection.avg_length,
            )
            ranked = self._rank(temp_collection, query, [])
            # Fade exact vocabulary overlap from the prompt body behind intent.
            items = []
            for doc, score, matches in ranked[: max(limit * 3, limit)]:
                if doc.id == prompt_id:
                    continue
                data = self._summary(doc, score, matches)
                data["reason"] = ("同主题 · " + " / ".join(matches[:2])) if matches else "语义邻近"
                items.append(data)
                if len(items) >= limit:
                    break
            return {
                "promptId": prompt_id,
                "query": prompt.title,
                "mode": "related",
                "items": items,
                "tookMs": 0.0,
            }

    def rag_context(self, query: str, limit: int = 5) -> dict[str, Any]:
        result = self.search_prompts(query=query, sort="relevance", limit=limit)
        excerpts = []
        for item in result["items"]:
            prompt = self._prompts.get(item["id"])
            excerpts.append(
                {
                    "id": item["id"],
                    "title": item["title"],
                    "categories": item["categories"],
                    "tags": item["tags"],
                    "text": (prompt.prompt if prompt else "")[:700],
                    "score": item.get("score", 0),
                }
            )
        context_lines = []
        for index, item in enumerate(excerpts, start=1):
            category_text = " / ".join(
                f"{dimension}·{'、'.join(values)}" for dimension, values in item["categories"].items()
            )
            context_lines.append(
                f"[{index}] {item['title']} ({category_text})\n{item['text']}"
            )
        return {
            "query": query,
            "mode": result["mode"],
            "results": excerpts,
            "context": "\n\n".join(context_lines),
            "tookMs": result["tookMs"],
        }


def parse_filters(filters: Iterable[str]) -> list[tuple[str, str]]:
    result: list[tuple[str, str]] = []
    for raw in filters:
        if not raw or ":" not in raw:
            continue
        dimension, value = raw.split(":", 1)
        dimension = dimension.strip()
        value = value.strip()
        if dimension and value:
            result.append((dimension, value))
    return result
