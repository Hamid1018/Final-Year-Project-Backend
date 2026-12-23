"""S2-11: Pluggable embedding generation service for SOP chunks and queries."""

import hashlib
import math
import threading

import numpy as np
from django.conf import settings

from ai.services.sop_chunking import tokenize_text

DEFAULT_EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
FALLBACK_EMBEDDING_MODEL = "hashed-ngram-384"
FALLBACK_EMBEDDING_DIM = 384

_MODEL_LOCK = threading.Lock()
_CACHED_ENCODER = {
    "key": None,
    "model_name": None,
    "dim": None,
    "tokenizer": None,
    "model": None,
    "backend": None,
    "load_error": None,
}


def _get_embedding_settings() -> tuple[str, str]:
    backend = (getattr(settings, "SOP_EMBEDDING_BACKEND", "auto") or "auto").strip().lower()
    model_name = (
        getattr(settings, "SOP_EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL)
        or DEFAULT_EMBEDDING_MODEL
    ).strip()
    return backend, model_name


def _load_transformers_encoder(model_name: str):
    import torch
    from transformers import AutoModel, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(model_name, local_files_only=True)
    model = AutoModel.from_pretrained(model_name, local_files_only=True)
    model.eval()
    dim = int(getattr(model.config, "hidden_size", 384))
    return tokenizer, model, dim, torch


def _ensure_encoder():
    backend, model_name = _get_embedding_settings()
    cache_key = (backend, model_name)

    if _CACHED_ENCODER["key"] == cache_key and _CACHED_ENCODER["backend"] is not None:
        return _CACHED_ENCODER

    with _MODEL_LOCK:
        if _CACHED_ENCODER["key"] == cache_key and _CACHED_ENCODER["backend"] is not None:
            return _CACHED_ENCODER

        if backend in ("auto", "transformers"):
            try:
                tokenizer, model, dim, _ = _load_transformers_encoder(model_name)
                _CACHED_ENCODER.update({
                    "key": cache_key,
                    "model_name": model_name,
                    "dim": dim,
                    "tokenizer": tokenizer,
                    "model": model,
                    "backend": "transformers",
                    "load_error": None,
                })
                return _CACHED_ENCODER
            except Exception as exc:
                if backend == "transformers":
                    raise RuntimeError(
                        f"Failed to load configured embedding model '{model_name}' from local cache: {exc}"
                    ) from exc
                load_err = str(exc)
        else:
            load_err = None

        _CACHED_ENCODER.update({
            "key": cache_key,
            "model_name": FALLBACK_EMBEDDING_MODEL,
            "dim": FALLBACK_EMBEDDING_DIM,
            "tokenizer": None,
            "model": None,
            "backend": "hash",
            "load_error": load_err,
        })
        return _CACHED_ENCODER


def _encode_hashed_vectors(texts: list[str], dim: int = FALLBACK_EMBEDDING_DIM) -> list[list[float]]:
    """Deterministic L2-normalized feature-hashing fallback when transformer weights are absent."""
    vectors = []
    for text in texts:
        tokens = tokenize_text(text)
        arr = np.zeros(dim, dtype=np.float32)
        features = list(tokens) + [
            f"{tokens[i]}_{tokens[i + 1]}" for i in range(len(tokens) - 1)
        ]
        for feat in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % dim
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            arr[idx] += sign
        norm = float(np.linalg.norm(arr))
        if norm > 0.0 and not math.isnan(norm):
            arr = arr / norm
        vectors.append([round(float(x), 6) for x in arr])
    return vectors


def _encode_transformers_vectors(encoder: dict, texts: list[str], batch_size: int = 16) -> list[list[float]]:
    import torch

    tokenizer = encoder["tokenizer"]
    model = encoder["model"]
    all_vecs = []

    for start in range(0, len(texts), batch_size):
        batch = texts[start : start + batch_size]
        encoded = tokenizer(
            batch,
            padding=True,
            truncation=True,
            max_length=512,
            return_tensors="pt",
        )
        with torch.no_grad():
            outputs = model(**encoded)
        token_embeddings = outputs.last_hidden_state
        mask = encoded["attention_mask"].unsqueeze(-1).expand(token_embeddings.size()).float()
        summed = torch.sum(token_embeddings * mask, dim=1)
        counts = torch.clamp(mask.sum(dim=1), min=1e-9)
        pooled = torch.nn.functional.normalize(summed / counts, p=2, dim=1)
        for row in pooled.cpu().numpy():
            all_vecs.append([round(float(x), 6) for x in row])

    return all_vecs


def get_embedding_backend_info() -> dict:
    encoder = _ensure_encoder()
    return {
        "backend": encoder["backend"],
        "model_name": encoder["model_name"],
        "embedding_dim": encoder["dim"],
        "load_error": encoder["load_error"],
    }


def format_chunk_for_embedding(
    document_code: str,
    version: str,
    title: str,
    section_number: str,
    section_title: str,
    iso17025_clause: str,
    content: str,
) -> str:
    sec = f"Section {section_number} {section_title}".strip() if section_number else section_title
    header = (
        f"{document_code} v{version} | {title} | {sec} | "
        f"ISO/IEC 17025 Clause {iso17025_clause or 'N/A'}"
    )
    return f"{header}\n{content}".strip()


def embed_texts(texts: list[str]) -> tuple[list[list[float]], dict]:
    """Returns (vectors, metadata) where metadata has backend, model_name, and embedding_dim."""
    if not texts:
        info = get_embedding_backend_info()
        return [], info

    encoder = _ensure_encoder()
    if encoder["backend"] == "transformers":
        vectors = _encode_transformers_vectors(encoder, texts)
    else:
        vectors = _encode_hashed_vectors(texts, dim=encoder["dim"])

    return vectors, {
        "backend": encoder["backend"],
        "model_name": encoder["model_name"],
        "embedding_dim": encoder["dim"],
    }


def embed_query(query: str) -> tuple[list[float], dict]:
    vectors, info = embed_texts([query or ""])
    return (vectors[0] if vectors else []), info
