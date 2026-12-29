"""S2-10: Section- and ISO/IEC 17025 clause-aware chunking for controlled SOPs."""

import hashlib
import re

from django.conf import settings

DEFAULT_MAX_CHUNK_CHARS = 1000
DEFAULT_OVERLAP_CHARS = 150

SOP_DOC_CODE_RE = re.compile(
    r"\b(?:[A-Z]{2,6}-[A-Z]{2,6}-SOP-\d{2,4}|SOP-[A-Z]{2,6}-\d{2,4})\b",
    re.IGNORECASE,
)
_SECTION_HEADER_RE = re.compile(
    r"^(?:#{1,4}\s+)?(?:(?:Section|Sec\.?|Clause)\s+)?(\d+(?:\.\d+){0,3})[\s:\-–]+([A-Za-z][^\n]{1,120})$",
    re.IGNORECASE,
)
_CLAUSE_RE = re.compile(
    r"\bclauses?\s+([4-8](?:\.[1-9]\d?){1,2})\b"
    r"|(?<!pH\s)(?<!Version\s)(?<![Vv]\s)\b([4-8]\.[1-9]\d?(?:\.[1-9]\d?)?)\b",
    re.IGNORECASE,
)
_SUBCLAUSE_LINE_RE = re.compile(r"^\s*(\d+\.\d+(?:\.\d+)?)(?=\s|$)", re.MULTILINE)
SHORT_LAB_ACRONYMS = {"ph", "qa", "qc", "pt", "uv", "ir", "gc", "lc", "ms"}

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
    "many", "much", "often",
}


def stem_token(token: str) -> str:
    """Lightweight suffix normalizer so inflections match across lexical and hash encoders."""
    if len(token) <= 3 or token.isdigit():
        return token
    for suffix, min_len in (
        ("ization", 9), ("ations", 8), ("ation", 7), ("itions", 8), ("ition", 7),
        ("ments", 7), ("ment", 6), ("ities", 7), ("ity", 5),
        ("ating", 7), ("ated", 6), ("ates", 7), ("ate", 6),
        ("ing", 5), ("ied", 5), ("ies", 5), ("ers", 5),
        ("shes", 6), ("ches", 6), ("xes", 5), ("zes", 5), ("sses", 6),
        ("ed", 4), ("s", 4),
    ):
        if suffix == "s" and token.endswith("ss"):
            continue
        if token.endswith(suffix) and len(token) >= min_len:
            stem = token[: -len(suffix)]
            if suffix in ("ied", "ies"):
                return stem + "y"
            if suffix in ("shes", "ches", "xes", "zes", "sses"):
                return token[:-2]
            return stem
    return token


def tokenize_text(text: str) -> list[str]:
    raw_tokens = re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", (text or "").lower())
    result = []
    for tok in raw_tokens:
        if "-" in tok:
            if len(tok) > 2:
                result.append(tok)
            for part in tok.split("-"):
                if part and (len(part) > 2 or part.isdigit() or part in SHORT_LAB_ACRONYMS) and part not in STOPWORDS:
                    result.append(stem_token(part))
        elif (len(tok) > 2 or tok in SHORT_LAB_ACRONYMS or re.match(r"^[1-9]$", tok)) and tok not in STOPWORDS:
            result.append(stem_token(tok))
    return result


def extract_referenced_clauses(text: str) -> list[str]:
    clauses = []
    seen = set()
    for match in _CLAUSE_RE.finditer(text or ""):
        clause = (match.group(1) or match.group(2) or "").strip()
        if clause and clause not in seen:
            seen.add(clause)
            clauses.append(clause)
    return clauses


def extract_internal_subclauses(text: str) -> list[str]:
    clauses = []
    seen = set()
    for match in _SUBCLAUSE_LINE_RE.finditer(text or ""):
        clause = match.group(1).strip()
        if clause and clause not in seen:
            seen.add(clause)
            clauses.append(clause)
    return clauses


def _compute_chunk_hash(text: str) -> str:
    normalized = re.sub(r"\s+", " ", (text or "").strip())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _split_oversized_block(block: str, max_chars: int, overlap_chars: int) -> list[str]:
    sentences = re.split(r"(?<=[.!?])\s+", block.strip())
    chunks = []
    current = ""
    for sent in sentences:
        if not current:
            current = sent
        elif len(current) + 1 + len(sent) <= max_chars:
            current = f"{current} {sent}"
        else:
            chunks.append(current)
            if overlap_chars > 0:
                tail = current[-overlap_chars:].lstrip()
                space_idx = tail.find(" ")
                if 0 < space_idx < len(tail) - 10:
                    tail = tail[space_idx + 1 :]
                current = f"{tail} {sent}".strip()
            else:
                current = sent
    if current:
        chunks.append(current)
    return chunks


def _split_long_section(body: str, max_chars: int, overlap_chars: int) -> list[str]:
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body or "") if p.strip()]
    if not paragraphs:
        return []

    chunks = []
    current = ""
    for para in paragraphs:
        if len(para) > max_chars:
            if current:
                chunks.append(current)
                current = ""
            chunks.extend(_split_oversized_block(para, max_chars, overlap_chars))
            continue

        if not current:
            current = para
        elif len(current) + 2 + len(para) <= max_chars:
            current = f"{current}\n\n{para}"
        else:
            chunks.append(current)
            if overlap_chars > 0:
                tail = current[-overlap_chars:].lstrip()
                space_idx = tail.find(" ")
                if 0 < space_idx < len(tail) - 10:
                    tail = tail[space_idx + 1 :]
                current = f"{tail}\n\n{para}".strip()
            else:
                current = para
    if current:
        chunks.append(current)
    return chunks


_EXPLICIT_HEADER_PREFIX_RE = re.compile(
    r"^(?:#{1,4}\s+|(?:Section|Sec\.?|Clause)\s+)",
    re.IGNORECASE,
)


def _is_section_heading(line: str, header_match) -> bool:
    """Distinguishes true SOP section headings from numbered clause sentences."""
    if not header_match:
        return False
    if _EXPLICIT_HEADER_PREFIX_RE.match(line):
        return True
    title = header_match.group(2).strip()
    # Sentence clauses end with terminal punctuation or contain multiple sentences
    if title.endswith((".", "?", "!")) or ". " in title:
        return False
    # Long procedural lead-in clauses ending with a colon ("check the following:")
    if title.endswith(":") and (len(title) > 45 or "," in title):
        return False
    return True


def chunk_sop_content(
    pages: list[tuple[int, str]],
    default_clause: str = "",
    max_chars: int | None = None,
    overlap_chars: int | None = None,
) -> list[dict]:
    """
    Splits SOP pages into section- and ISO/IEC 17025 clause-aware chunks with overlap.
    Preserves `section_number`, `section_title`, `iso17025_clause`, `clauses_referenced`,
    `page_number`, `chunk_index`, `chunk_hash`, and `token_count`.
    """
    if max_chars is None:
        max_chars = int(getattr(settings, "SOP_CHUNK_MAX_CHARS", DEFAULT_MAX_CHUNK_CHARS))
    if overlap_chars is None:
        overlap_chars = int(getattr(settings, "SOP_CHUNK_OVERLAP_CHARS", DEFAULT_OVERLAP_CHARS))
    overlap_chars = max(0, min(overlap_chars, max_chars // 3))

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
            stripped = raw_line.strip()
            header_match = _SECTION_HEADER_RE.match(stripped)
            if _is_section_heading(stripped, header_match):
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
        parts = _split_long_section(body, max_chars=max_chars, overlap_chars=overlap_chars)
        for part in parts:
            iso_referenced = extract_referenced_clauses(f"{sec_title} {part}")
            sub_clauses = extract_internal_subclauses(part)
            primary_clause = default_clause or (iso_referenced[0] if iso_referenced else "")
            all_referenced = []
            for cl in ([default_clause] if default_clause else []) + iso_referenced + sub_clauses:
                if cl and cl not in all_referenced:
                    all_referenced.append(cl)
            chunks.append({
                "chunk_index": chunk_index,
                "section_number": sec_num,
                "section_title": sec_title,
                "iso17025_clause": primary_clause,
                "clauses_referenced": all_referenced,
                "page_number": page_num,
                "content": part,
                "chunk_hash": _compute_chunk_hash(part),
                "token_count": len(tokenize_text(part)),
            })
            chunk_index += 1
    return chunks
