# SOP AI Assistant — Evidence Sufficiency & Refusal Rules (`A1-04`)

**User Story (`A1-04`):**  
*As a laboratory technician, I want to receive a no-answer response when evidence is insufficient so that the assistant does not invent instructions.*

---

## Evidence Sufficiency Decision Matrix (`S2-22`)

Every retrieved candidate set passes through `assess_evidence_sufficiency(question, retrieved_chunks)` in `ai/services/sop_evidence.py` before answer generation:

| Outcome | `generation_mode` | `has_sufficient_evidence` | `needs_clarification` | Trigger Conditions |
| :--- | :--- | :---: | :---: | :--- |
| **Sufficient** | `llm` / `extractive_fallback` | `True` | `False` | Top passage meets `MIN_SUFFICIENT_HYBRID` (`0.25`) or `MIN_SUFFICIENT_LEXICAL` (`0.16`) or explicit SOP code/clause match, and query is specific enough to answer directly. |
| **Clarification Needed** | `clarification` | `False` | `True` | (a) Borderline relevance (`0.14 <= top_score < 0.25` in hybrid or `0.10 <= top_score < 0.16` in lexical), OR (b) ambiguous 1–2 word generic query matching multiple SOPs closely (`gap < 0.06` with `top_score < 0.48`), OR (c) LLM responds with `[CLARIFICATION_NEEDED]`. |
| **Insufficient Evidence** | `no_evidence` | `False` | `False` | Zero permitted passages retrieved, top score below minimum floor, zero meaningful query-term/semantic support, OR LLM responds with `[INSUFFICIENT_EVIDENCE]`. |

---

## Grounding & Citation Guarantees (`S2-24`, `S2-25`)

1. **No Invented Instructions:** When outcome is `no_evidence`, `citations` is always `[]` and a deterministic refusal message is returned.
2. **Clarification Without Guessing:** When outcome is `clarification`, the assistant presents candidate effective SOP sections as selectable clarification options instead of guessing a single procedure.
3. **Mandatory Provenance:** Supported answers (both LLM-generated and extractive fallback) must identify the **document code & title**, **version**, and **ISO/IEC 17025 clause or section number**.
