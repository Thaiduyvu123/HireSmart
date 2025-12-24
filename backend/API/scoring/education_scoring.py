"""Education scoring with a safe fallback when heavy ML packages are missing.

If `sentence_transformers` (and `sklearn`) are available we use semantic
embeddings; otherwise we fall back to lightweight rule- and token-overlap
heuristics so the server can start without the heavy dependencies.
"""

try:
    from sentence_transformers import SentenceTransformer
    from sklearn.metrics.pairwise import cosine_similarity
    import numpy as np
    ST_AVAILABLE = True
except Exception:
    SentenceTransformer = None
    cosine_similarity = None
    np = None
    ST_AVAILABLE = False

import re
from functools import lru_cache
from typing import List, Tuple
import logging


model_name: str = "sentence-transformers/LaBSE"
if ST_AVAILABLE:
    # Load model once when available
    try:
        model = SentenceTransformer(model_name)
    except Exception:
        logging.exception("Failed to load SentenceTransformer model; disabling semantic scoring")
        model = None
        ST_AVAILABLE = False
else:
    model = None

# Compile regex once
clean_pattern = re.compile(r"[^\w\s]")

# Rule-based degrees
degrees = {
    "phd": 100,
    "tiến sĩ": 100,
    "master": 80,
    "thạc sĩ": 80,
    "bachelor": 60,
    "đại học": 60,
    "college": 40,
    "cao đẳng": 40,
    "phổ thông": 20,
    "trung cấp": 20,
}

# Field list
field_list = [
    "kế toán",
    "accounting",
    "tài chính",
    "finance",
    "quản trị",
    "management",
    "marketing",
    "công nghệ thông tin",
    "information technology",
    "it",
    "data science",
    "machine learning",
    "ngôn ngữ",
    "language",
    "thiết kế",
    "design",
    "kinh tế",
    "economics",
    "logistics",
    "nhân sự",
    "human resources",
    "bán hàng",
    "sales",
]

if ST_AVAILABLE and model is not None:
    # Pre-compute embeddings of all fields
    field_embeddings = model.encode(
        field_list,
        batch_size=32,
        show_progress_bar=False,
        convert_to_numpy=True,
    )
else:
    field_embeddings = None


@lru_cache(maxsize=1000)
def clean_text(text: str) -> str:
    """Cache kết quả clean text"""
    text = (text or "").lower()
    text = clean_pattern.sub(" ", text)
    return " ".join(text.split())  # Remove extra whitespace

def generate_relevant_keywords(
    jd_text: str, threshold: float = 0.6
) -> List[str]:
    """
    Tối ưu: encode JD một lần, so sánh với tất cả fields cùng lúc
    """
    jd_text = clean_text(jd_text)

    # Preferred path: semantic similarity using embeddings
    if ST_AVAILABLE and model is not None and field_embeddings is not None:
        jd_emb = model.encode([jd_text], convert_to_numpy=True)[0]
        similarities = cosine_similarity([jd_emb], field_embeddings)[0]
        keywords = []
        for field, sim in zip(field_list, similarities):
            if sim >= threshold:
                keywords.append(field)
                logging.debug("Matched field: %s (similarity=%s)", field, sim)
        return keywords

    # Fallback: token/substring matching
    keywords = []
    tokens = set(jd_text.split())
    for field in field_list:
        f = field.lower()
        if f in jd_text:
            keywords.append(field)
            continue
        # word overlap heuristic
        f_tokens = set(f.split())
        if f_tokens and (len(f_tokens & tokens) / max(1, len(f_tokens)) >= 0.5):
            keywords.append(field)
    return keywords

def score_education_rule(cv_text: str, relevant_keywords: List[str]) -> float:
    """Rule-based scoring"""
    cv_text = clean_text(cv_text)
    score = 0

    # Tìm degree cao nhất
    for degree, base_score in degrees.items():
        if degree in cv_text:
            score = base_score
            break

    # Bonus nếu có keyword liên quan
    if any(keyword in cv_text for keyword in relevant_keywords):
        score += 10

    return min(score, 100)

def score_education_semantic(cv_text: str, target_description: str) -> float:
    """Semantic similarity scoring"""
    cv_text = clean_text(cv_text)
    target_description = clean_text(target_description)
    # If embeddings are available, use them
    if ST_AVAILABLE and model is not None:
        try:
            embeddings = model.encode([cv_text, target_description], convert_to_numpy=True)
            sim = cosine_similarity([embeddings[0]], [embeddings[1]])[0][0]
            return float(sim * 100)
        except Exception:
            logging.exception("Semantic scoring failed; falling back to token-overlap heuristic")

    # Fallback: simple token-overlap similarity (0..100)
    a = set(cv_text.split())
    b = set(target_description.split())
    if not a or not b:
        return 0.0
    inter = a & b
    sim_ratio = len(inter) / max(len(a), len(b))
    return float(sim_ratio * 100)

def score_education(
    cv_text: str,
    jd_text: str,
    rule_weight: float = 0.7,
    semantic_weight: float = 0.3,
) -> Tuple[float, dict]:
    """
    Kết hợp rule-based và semantic scoring
    Returns: (final_score, details_dict)
    """
    # --- Normalize inputs: đảm bảo là string (fix lỗi TypeError khi truyền dict)
    def _to_text(x):
        if x is None:
            return ""
        if isinstance(x, dict):
            # join các trường thường gặp; an toàn hơn so với str(dict)
            parts = []
            for k in ['degree','institution','major','description','education','school','field']:
                if k in x and x[k]:
                    parts.append(str(x[k]))
            # fallback: nếu không có keys phổ thông, join all values
            if not parts:
                parts = [str(v) for v in x.values() if v]
            return " ".join(parts)
        if isinstance(x, (list, tuple, set)):
            return " ".join(str(i) for i in x)
        return str(x)

    cv_text = _to_text(cv_text)
    jd_text = _to_text(jd_text)


    # Step 1: Extract relevant keywords
    relevant_keywords = generate_relevant_keywords(jd_text)

    # Step 2: Rule-based score
    rule_score = score_education_rule(cv_text, relevant_keywords)

    # Step 3: Semantic score
    semantic_score = score_education_semantic(cv_text, jd_text)

    # Step 4: Combine
    final_score = rule_weight * rule_score + semantic_weight * semantic_score

    details = {
        "total_score": round(final_score, 2),
        "rule_score": rule_score,
        "semantic_score": semantic_score,
        "relevant_keywords": relevant_keywords,
    }

    return details
