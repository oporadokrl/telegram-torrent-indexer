"""Hybrid content-based + collaborative filtering recommender for torrents."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import PurePosixPath

from .database import TorrentDatabase, TorrentRecord

_TOKEN_RE = re.compile(r"[a-z0-9]{2,}")
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "from",
        "that",
        "this",
        "com",
        "para",
        "por",
        "dos",
        "das",
        "uma",
        "uns",
        "umas",
        "que",
        "nao",
        "sim",
        "www",
        "http",
        "https",
        "torrent",
        "file",
        "files",
    }
)


@dataclass(frozen=True, slots=True)
class Recommendation:
    """A recommended torrent with score breakdown and human-readable reasons."""

    record: TorrentRecord
    score: float
    content_score: float
    collab_score: float
    reasons: list[str]


def _normalize_text(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_like = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return ascii_like.lower()


def _tokenize(text: str) -> list[str]:
    return [tok for tok in _TOKEN_RE.findall(_normalize_text(text)) if tok not in _STOPWORDS]


def _extract_features(record: TorrentRecord) -> dict[str, float]:
    features: dict[str, float] = {}

    for tag in record.tags:
        norm_tag = _normalize_text(tag).strip()
        if norm_tag:
            key = f"tag:{norm_tag}"
            features[key] = features.get(key, 0.0) + 2.5

    for tok in _tokenize(record.name):
        key = f"tok:{tok}"
        features[key] = features.get(key, 0.0) + 1.5

    if record.comment:
        for tok in _tokenize(record.comment):
            key = f"tok:{tok}"
            features[key] = features.get(key, 0.0) + 0.8

    seen_exts: set[str] = set()
    for entry in record.files[:50]:
        suffix = PurePosixPath(entry.path).suffix.lower()
        if suffix and 1 < len(suffix) <= 8 and suffix not in seen_exts:
            seen_exts.add(suffix)
            key = f"ext:{suffix}"
            features[key] = features.get(key, 0.0) + 1.0

    return features


def _l2_normalize(vec: dict[str, float]) -> dict[str, float]:
    norm = math.sqrt(sum(v * v for v in vec.values()))
    if norm <= 0.0:
        return {}
    return {k: v / norm for k, v in vec.items()}


def _format_reasons(contributions: list[tuple[str, float]], has_collab: bool) -> list[str]:
    tags: list[str] = []
    tokens: list[str] = []
    exts: list[str] = []

    for feat, _ in sorted(contributions, key=lambda item: item[1], reverse=True):
        if feat.startswith("tag:") and len(tags) < 3:
            tags.append(f"#{feat[4:]}")
        elif feat.startswith("tok:") and len(tokens) < 3:
            tokens.append(feat[4:])
        elif feat.startswith("ext:") and len(exts) < 2:
            exts.append(feat[4:])

    reasons: list[str] = []
    if tags:
        reasons.append(f"tags: {', '.join(tags)}")
    if tokens:
        reasons.append(f"termos: {', '.join(tokens)}")
    if exts:
        reasons.append(f"formato: {', '.join(exts)}")
    if has_collab:
        reasons.append("usuários similares também baixaram")
    return reasons or ["perfil semelhante"]


class TorrentRecommender:
    """Computes personalized torrent recommendations from user download history."""

    def __init__(self, db: TorrentDatabase) -> None:
        self.db = db

    def recommend_for_user(self, user_id: int, *, limit: int = 10) -> list[Recommendation]:
        """Return up to `limit` personalized recommendations for `user_id`."""
        history = self.db.get_user_download_history(user_id, limit=50)
        downloaded_ids = {rec.id for rec in history}

        if not history:
            return self._cold_start(exclude_ids=downloaded_ids, limit=limit)

        catalog = self.db.get_all_torrents(limit=2000)
        candidates = [rec for rec in catalog if rec.id not in downloaded_ids]
        if not candidates:
            return []

        # Ensure all history items are included in IDF calculation
        all_docs_by_id: dict[int, TorrentRecord] = {rec.id: rec for rec in catalog}
        for rec in history:
            all_docs_by_id.setdefault(rec.id, rec)

        raw_features: dict[int, dict[str, float]] = {}
        doc_freq: Counter[str] = Counter()
        for tid, rec in all_docs_by_id.items():
            feats = _extract_features(rec)
            raw_features[tid] = feats
            for feat in feats:
                doc_freq[feat] += 1

        total_docs = len(all_docs_by_id)
        idf = {
            feat: math.log((total_docs + 1) / (df + 1)) + 1.0
            for feat, df in doc_freq.items()
        }

        tfidf_vecs: dict[int, dict[str, float]] = {}
        for tid, feats in raw_features.items():
            weighted = {feat: tf * idf[feat] for feat, tf in feats.items()}
            tfidf_vecs[tid] = _l2_normalize(weighted)

        # Build recency-weighted user profile vector
        user_profile: dict[str, float] = {}
        for idx, rec in enumerate(history):
            recency_weight = 1.0 / (1.0 + 0.15 * idx)
            for feat, val in tfidf_vecs.get(rec.id, {}).items():
                user_profile[feat] = user_profile.get(feat, 0.0) + recency_weight * val
        user_vec = _l2_normalize(user_profile)

        # Collaborative filtering via Jaccard similarity over download sets
        collab_raw = self._compute_collaborative_scores(user_id, downloaded_ids)
        max_collab = max(collab_raw.values(), default=0.0)
        has_collab_signal = max_collab > 0.0

        scored: list[Recommendation] = []
        for cand in candidates:
            cand_vec = tfidf_vecs.get(cand.id, {})
            contributions: list[tuple[str, float]] = []
            content_score = 0.0
            for feat, cand_val in cand_vec.items():
                user_val = user_vec.get(feat, 0.0)
                if user_val > 0.0:
                    contrib = user_val * cand_val
                    content_score += contrib
                    contributions.append((feat, contrib))

            collab_score = (collab_raw.get(cand.id, 0.0) / max_collab) if has_collab_signal else 0.0
            final_score = (
                0.70 * content_score + 0.30 * collab_score
                if has_collab_signal
                else content_score
            )
            if final_score <= 0.0:
                continue

            reasons = _format_reasons(contributions, has_collab=collab_score > 0.0)
            scored.append(
                Recommendation(
                    record=cand,
                    score=final_score,
                    content_score=content_score,
                    collab_score=collab_score,
                    reasons=reasons,
                )
            )

        scored.sort(key=lambda r: (r.score, r.record.id), reverse=True)
        if scored:
            return scored[:limit]

        return self._cold_start(exclude_ids=downloaded_ids, limit=limit)

    def _compute_collaborative_scores(
        self,
        user_id: int,
        user_downloaded: set[int],
    ) -> dict[int, float]:
        if not user_downloaded:
            return {}
        all_sets = self.db.get_all_user_download_sets()
        scores: dict[int, float] = {}
        for other_id, other_set in all_sets.items():
            if other_id == user_id or not other_set:
                continue
            overlap = len(user_downloaded & other_set)
            if overlap == 0:
                continue
            union = len(user_downloaded | other_set)
            jaccard = overlap / union
            for cand_id in other_set - user_downloaded:
                scores[cand_id] = scores.get(cand_id, 0.0) + jaccard
        return scores

    def _cold_start(self, *, exclude_ids: set[int], limit: int) -> list[Recommendation]:
        popular = self.db.get_popular_torrents(exclude_ids=exclude_ids, limit=limit)
        recs: list[Recommendation] = []
        for record, dl_count in popular:
            reason = f"popular ({dl_count} download(s))" if dl_count > 0 else "adicionado recentemente"
            recs.append(
                Recommendation(
                    record=record,
                    score=0.0,
                    content_score=0.0,
                    collab_score=0.0,
                    reasons=[reason],
                )
            )
        return recs
