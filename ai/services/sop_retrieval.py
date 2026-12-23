import hashlib
import math
import re
from collections import Counter

from django.db import transaction
from django.db.models import Max
from pypdf import PdfReader

from ai.models import SOPChunk, SOPDocument

DEFAULT_TOP_K = 4
MIN_SIMILARITY_SCORE = 0.14
MIN_EXACT_MATCH_SCORE = 0.10
MAX_CHUNK_CHARS = 1200

STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "if", "then", "else", "when", "what",
    "which", "who", "whom", "where", "why", "how", "is", "are", "was", "were",
    "be", "been", "being", "have", "has", "had", "do", "does", "did", "can",
    "could", "should", "would", "may", "might", "must", "will", "shall", "to",
    "of", "in", "on", "at", "by", "for", "with", "from", "into", "about", "as",
    "that", "this", "these", "those", "it", "its", "they", "their", "them",
    "we", "our", "you", "your", "i", "me", "my", "please", "tell", "give",
    "explain", "describe", "procedure", "sop", "document", "according", "under",
    "need", "needs", "want", "know", "per", "any", "all", "no", "not", "also",
    "only", "used", "use", "using", "there", "here", "over", "after", "before",
    "during", "between", "through", "such", "than", "very", "more", "most",
}

_SECTION_HEADER_RE = re.compile(
    r"^(?:#{1,3}\s+)?(\d+(?:\.\d+){0,3})\s+([A-Za-z][^\n]{1,120})$"
)
_DOC_CODE_RE = re.compile(r"\bSOP-[A-Z]{2,6}-\d{2,4}\b", re.IGNORECASE)
_CLAUSE_RE = re.compile(r"\bclause\s+(\d+(?:\.\d+){1,2})\b|\b([4-8]\.\d{1,2}(?:\.\d{1,2})?)\b", re.IGNORECASE)

_INDEX_CACHE = {
    "signature": None,
    "records": [],
    "idf": {},
}


def invalidate_sop_index_cache():
    _INDEX_CACHE["signature"] = None
    _INDEX_CACHE["records"] = []
    _INDEX_CACHE["idf"] = {}


def _stem_token(token: str) -> str:
    """Lightweight suffix normalizer so inflections match without external NLP downloads."""
    if len(token) <= 3 or token.isdigit():
        return token
    for suffix, min_len in (
        ("ization", 9), ("ations", 8), ("ation", 7), ("itions", 8), ("ition", 7),
        ("ments", 7), ("ment", 6), ("ities", 7), ("ity", 5), ("ating", 7),
        ("ated", 6), ("ing", 5), ("ied", 5), ("ies", 5), ("ers", 5),
        ("ed", 4), ("es", 4), ("s", 4),
    ):
        if token.endswith(suffix) and len(token) >= min_len:
            stem = token[: -len(suffix)]
            if suffix in ("ied", "ies"):
                return stem + "y"
            if suffix in ("ating", "ated"):
                return stem + "at"
            return stem
    return token


def _tokenize(text: str) -> list[str]:
    raw_tokens = re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", (text or "").lower())
    result = []
    for tok in raw_tokens:
        if "-" in tok:
            # Keep compound code tokens (e.g. sop-cal-001) and constituent words
            if len(tok) > 2:
                result.append(tok)
            parts = [p for p in tok.split("-") if p]
            for part in parts:
                if (len(part) > 2 or part.isdigit()) and part not in STOPWORDS:
                    result.append(_stem_token(part))
        elif (len(tok) > 2 or re.match(r"^[4-8]$", tok)) and tok not in STOPWORDS:
            result.append(_stem_token(tok))
    return result


def compute_text_sha256(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def extract_text_from_sop_file(file_path: str) -> list[tuple[int, str]]:
    """Returns list of (page_number, page_text) tuples from a PDF or UTF-8 text file."""
    lower = (file_path or "").lower()
    if lower.endswith(".pdf"):
        reader = PdfReader(file_path)
        pages = []
        for idx, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            if text:
                pages.append((idx, text))
        return pages

    with open(file_path, mode="r", encoding="utf-8", errors="replace") as handle:
        content = handle.read().strip()
    return [(1, content)] if content else []


def _split_long_section(body: str, max_chars: int = MAX_CHUNK_CHARS) -> list[str]:
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body or "") if p.strip()]
    if not paragraphs:
        return []
    chunks = []
    current = ""
    for para in paragraphs:
        if not current:
            current = para
        elif len(current) + 2 + len(para) <= max_chars:
            current = f"{current}\n\n{para}"
        else:
            chunks.append(current)
            current = para
    if current:
        chunks.append(current)
    return chunks


def chunk_sop_content(pages: list[tuple[int, str]], default_clause: str = "") -> list[dict]:
    """Splits SOP pages into section-aware chunks preserving section numbers and pages."""
    sections = []
    for page_num, page_text in pages:
        current_num = ""
        current_title = "General"
        buffer_lines = []

        def flush():
            body = "\n".join(buffer_lines).strip()
            if body:
                sections.append((page_num, current_num, current_title, body))

        for raw_line in (page_text or "").splitlines():
            line = raw_line.strip()
            header_match = _SECTION_HEADER_RE.match(line)
            if header_match:
                flush()
                current_num = header_match.group(1).strip()
                current_title = header_match.group(2).strip().rstrip(":")
                buffer_lines = []
            else:
                buffer_lines.append(raw_line)
        flush()

    chunks = []
    chunk_index = 0
    for page_num, sec_num, sec_title, body in sections:
        parts = _split_long_section(body)
        for part in parts:
            clause = default_clause
            clause_match = _CLAUSE_RE.search(f"{sec_title} {part}")
            if clause_match:
                matched_clause = clause_match.group(1) or clause_match.group(2)
                if matched_clause and not clause:
                    clause = matched_clause
            chunks.append({
                "chunk_index": chunk_index,
                "section_number": sec_num,
                "section_title": sec_title,
                "iso17025_clause": clause,
                "page_number": page_num,
                "content": part,
                "token_count": len(_tokenize(part)),
            })
            chunk_index += 1
    return chunks


@transaction.atomic
def index_sop_document(doc: SOPDocument) -> int:
    """
    Indexes an effective SOPDocument into SOPChunk rows.
    Draft, superseded, withdrawn, or soft-deleted documents have chunks cleared
    so obsolete instructions are never retrieved.
    """
    doc.chunks.all().delete()

    if doc.is_deleted or doc.status != "effective":
        invalidate_sop_index_cache()
        return 0

    pages = []
    if doc.file:
        try:
            pages = extract_text_from_sop_file(doc.file.path)
        except Exception:
            pages = []
    if not pages and doc.raw_content.strip():
        pages = [(1, doc.raw_content.strip())]

    if not pages:
        invalidate_sop_index_cache()
        return 0

    combined_text = "\n\n".join(text for _, text in pages)
    new_checksum = compute_text_sha256(combined_text)
    if doc.sha256_checksum != new_checksum:
        doc.sha256_checksum = new_checksum
        doc.save(update_fields=["sha256_checksum", "updated_at"])

    chunk_dicts = chunk_sop_content(pages, default_clause=doc.iso17025_clause)
    SOPChunk.objects.bulk_create([
        SOPChunk(document=doc, **c) for c in chunk_dicts
    ])
    invalidate_sop_index_cache()
    return len(chunk_dicts)


def _get_index_signature():
    qs = SOPChunk.objects.filter(
        document__status="effective",
        document__is_deleted=False,
    )
    agg = qs.aggregate(max_doc_updated=Max("document__updated_at"))
    return (qs.count(), agg["max_doc_updated"])


def build_sop_index(force_rebuild: bool = False):
    signature = _get_index_signature()
    if (
        not force_rebuild
        and _INDEX_CACHE["signature"] == signature
        and _INDEX_CACHE["records"] is not None
    ):
        return _INDEX_CACHE["records"], _INDEX_CACHE["idf"]

    chunks = (
        SOPChunk.objects.filter(
            document__status="effective",
            document__is_deleted=False,
        )
        .select_related("document")
        .order_by("document__document_code", "chunk_index")
    )

    records = []
    for chunk in chunks:
        doc = chunk.document
        searchable = (
            f"{doc.document_code} {doc.title} {doc.category} "
            f"{doc.iso17025_clause} {chunk.iso17025_clause} "
            f"{chunk.section_number} {chunk.section_title} {chunk.section_title} "
            f"{chunk.content}"
        )
        tokens = _tokenize(searchable)
        records.append({
            "chunk_id": str(chunk.id),
            "document_id": str(doc.id),
            "document_code": doc.document_code,
            "title": doc.title,
            "version": doc.version,
            "status": doc.status,
            "category": doc.category,
            "owner_role": doc.owner_role,
            "iso17025_clause": chunk.iso17025_clause or doc.iso17025_clause,
            "effective_date": doc.effective_date.isoformat() if doc.effective_date else "",
            "review_due_date": doc.review_due_date.isoformat() if doc.review_due_date else "",
            "is_synthetic": doc.is_synthetic,
            "section_number": chunk.section_number,
            "section_title": chunk.section_title,
            "page_number": chunk.page_number,
            "chunk_index": chunk.chunk_index,
            "content": chunk.content,
            "tf": Counter(tokens),
        })

    doc_count = len(records) or 1
    df = Counter()
    for rec in records:
        for term in rec["tf"].keys():
            df[term] += 1

    idf = {
        term: math.log((doc_count + 1) / (freq + 1)) + 1.0
        for term, freq in df.items()
    }

    for rec in records:
        # Sublinear TF prevents repeated generic terms from drowning rare section-specific terms
        vec = {term: (1.0 + math.log(count)) * idf.get(term, 1.0) for term, count in rec["tf"].items()}
        norm = math.sqrt(sum(val * val for val in vec.values())) or 1.0
        rec["vec"] = {term: val / norm for term, val in vec.items()}

    _INDEX_CACHE["signature"] = signature
    _INDEX_CACHE["records"] = records
    _INDEX_CACHE["idf"] = idf
    return records, idf


def _build_excerpt(content: str, query_tokens: set[str], max_len: int = 340) -> str:
    cleaned = re.sub(r"\s+", " ", (content or "")).strip()
    if len(cleaned) <= max_len:
        return cleaned

    sentences = re.split(r"(?<=[.!?])\s+", cleaned)
    best_idx = 0
    best_hits = -1
    for idx, sent in enumerate(sentences):
        sent_tokens = set(_tokenize(sent))
        hits = len(sent_tokens & query_tokens)
        if hits > best_hits:
            best_hits = hits
            best_idx = idx

    snippet = " ".join(sentences[best_idx : best_idx + 2]).strip()
    if not snippet:
        snippet = cleaned[:max_len]
    if len(snippet) > max_len:
        snippet = snippet[: max_len - 3].rstrip() + "..."
    return snippet


def retrieve_relevant_sop_chunks(
    question: str,
    user=None,
    top_k: int = DEFAULT_TOP_K,
    min_score: float = MIN_SIMILARITY_SCORE,
) -> list[dict]:
    """
    Retrieves ranked effective SOP chunks matching `question`.
    `user` is accepted as an explicit extension point for A1-03 permission filtering.
    """
    _ = user
    records, idf = build_sop_index()
    if not records:
        return []

    query_tokens = _tokenize(question)
    if not query_tokens:
        return []

    q_tf = Counter(query_tokens)
    q_raw = {term: count * idf.get(term, 1.0) for term, count in q_tf.items()}
    q_norm = math.sqrt(sum(val * val for val in q_raw.values())) or 1.0
    q_vec = {term: val / q_norm for term, val in q_raw.items()}
    q_token_set = set(query_tokens)

    explicit_codes = {m.upper() for m in _DOC_CODE_RE.findall(question or "")}
    explicit_clauses = {
        (m.group(1) or m.group(2))
        for m in _CLAUSE_RE.finditer(question or "")
        if (m.group(1) or m.group(2))
    }

    scored = []
    for rec in records:
        matched_tokens = [term for term in q_vec if term in rec["vec"]]
        code_hit = rec["document_code"].upper() in explicit_codes
        clause_hit = bool(
            explicit_clauses
            and rec["iso17025_clause"]
            and any(rec["iso17025_clause"].startswith(cl) for cl in explicit_clauses)
        )

        # Avoid accidental single-word noise matches unless code/clause was requested explicitly
        if not code_hit and not clause_hit:
            if len(q_token_set) >= 2 and len(matched_tokens) < 2:
                continue
            if len(q_token_set) == 1 and len(matched_tokens) < 1:
                continue

        sim = sum(q_vec[term] * rec["vec"].get(term, 0.0) for term in q_vec)
        boost = (0.35 if code_hit else 0.0) + (0.18 if clause_hit else 0.0)
        final_score = min(sim + boost, 0.99)
        effective_min = MIN_EXACT_MATCH_SCORE if (code_hit or clause_hit) else min_score

        if final_score < effective_min:
            continue

        scored.append((final_score, rec))

    scored.sort(key=lambda item: item[0], reverse=True)

    results = []
    for rank, (score, rec) in enumerate(scored[:top_k], start=1):
        results.append({
            "citation_label": f"S{rank}",
            "chunk_id": rec["chunk_id"],
            "document_id": rec["document_id"],
            "document_code": rec["document_code"],
            "title": rec["title"],
            "version": rec["version"],
            "status": rec["status"],
            "category": rec["category"],
            "owner_role": rec["owner_role"],
            "iso17025_clause": rec["iso17025_clause"],
            "effective_date": rec["effective_date"],
            "review_due_date": rec["review_due_date"],
            "section_number": rec["section_number"],
            "section_title": rec["section_title"],
            "page_number": rec["page_number"],
            "chunk_index": rec["chunk_index"],
            "excerpt": _build_excerpt(rec["content"], q_token_set),
            "content": rec["content"],
            "relevance_score": round(score, 4),
            "relevance_percentage": round(score * 100, 1),
            "is_synthetic": rec["is_synthetic"],
        })
    return results
