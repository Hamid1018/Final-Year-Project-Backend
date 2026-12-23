# SOP AI Assistant — Requirements & Q&A Workflow Specification (`A1-01`)

**User Story (`A1-01`):**  
*As an analyst, I want to ask SOP questions in a chat interface so that procedures are easier to find.*

**Acceptance Criteria:**
- Questions can be submitted from an authenticated interface.
- Answers include relevant approved (`effective`) document citations with document details.
- Outputs are strictly advisory; draft, superseded, or withdrawn SOPs are excluded from retrieval.
- Missing or insufficient SOP evidence returns a grounded no-answer response rather than invented instructions.

---

## End-to-End Question-Answer Workflow

```text
Authenticated Analyst (React SPA)
  │
  │ 1. Clicks SOP Assistant button beside Notification Bell in Navbar
  │ 2. Opens right-side slide-over chat drawer
  │ 3. Submits question (+ optional session_id) with Token / X-ROLE-ID headers
  ▼
POST /api/ai/sop/chat/  (Django REST Framework, IsAuthenticated)
  │
  │ 4. Validate question (non-empty, max 1500 chars) & session ownership
  │ 5. Save user SOPChatMessage in DB
  ▼
SOP Retrieval Service  (ai/services/sop_retrieval.py)
  │
  │ 6. Query only SOPChunk rows from SOPDocument(status="effective", is_deleted=False)
  │ 7. Compute L2-normalized TF-IDF cosine similarity + code/section/clause boosts
  │ 8. Apply minimum relevance threshold & token-overlap check
  ▼
  ├─► [No relevant chunks] ──► Return grounded refusal (generation_mode="no_evidence", citations=[])
  │
  └─► [Relevant chunks found]
        ▼
      Answer Generation Service  (ai/services/sop_answer_generator.py)
        │
        │ 9. If LLM_API_KEY is set: call configured LLM provider via REST
        │    (auto-detected from key prefix or overridden by LLM_PROVIDER/LLM_MODEL/LLM_BASE_URL)
        │    with strict RAG prompt requiring [S1], [S2], ... inline citations.
        │ 10. If LLM_API_KEY is missing or provider call fails:
        │     fall back deterministically to extractive grounded summary
        │     (generation_mode="extractive_fallback", clear llm_notice).
        ▼
      Save assistant SOPChatMessage (content, citations, model_used, generation_mode, latency_ms)
        │
        ▼
      Return JSON response to frontend
        │
        ▼
      Right-side Chat Drawer renders answer, inline [S#] citation pills,
      expandable citation cards (code, title, version, effective date, section,
      ISO 17025 clause, page, relevance, excerpt), and full SOP section preview.
```

---

## API Contract (`/api/ai/sop/`)

All endpoints require an authenticated user (`401 Unauthorized` otherwise).

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `POST` | `/api/ai/sop/chat/` | Submit a question (`{ question, session_id? }`) and receive a cited answer |
| `GET` | `/api/ai/sop/sessions/` | List the authenticated user's chat sessions |
| `GET` | `/api/ai/sop/sessions/<uuid:session_id>/` | Retrieve messages for a session owned by the user |
| `DELETE` | `/api/ai/sop/sessions/<uuid:session_id>/` | Delete a session owned by the user |
| `GET` | `/api/ai/sop/documents/` | List indexed `effective` SOP documents |
| `GET` | `/api/ai/sop/documents/<uuid:document_id>/` | View metadata and sections of an `effective` SOP document |

---

## Environment Configuration (`.env`)

- `LLM_API_KEY=` — API key for your chosen LLM provider. Auto-detection rules:
  - `AIza...` → Google Gemini (`gemini-2.5-flash`)
  - `gsk_...` → Groq (`llama-3.3-70b-versatile`)
  - `sk-or-...` → OpenRouter (`openai/gpt-4o-mini`)
  - `sk-ant-...` → Anthropic (`claude-3-5-sonnet-latest`)
  - `sk-...` → OpenAI (`gpt-4o-mini`)
- Optional overrides: `LLM_PROVIDER`, `LLM_MODEL`, `LLM_BASE_URL`.

If `LLM_API_KEY` is omitted, the endpoint still operates in `extractive_fallback` mode so development, demos, and automated tests remain functional without inventing answers.

---

## Governance & Alignment with Later Stories

- **ISO/IEC 17025 Alignment:** Only `effective` documents are retrievable; every assistant response logs `model_used`, `generation_mode`, `retrieved_chunk_ids`, `citations`, `has_sufficient_evidence`, and `latency_ms`.
- **Extension Point for `A1-02`:** `sop_retrieval.py` is isolated behind `index_sop_document()` and `retrieve_relevant_sop_chunks()` so dense embeddings / `pgvector` can replace TF-IDF scoring without changing API views or UI.
- **Extension Point for `A1-03`:** `retrieve_relevant_sop_chunks()` already accepts `user=` so role/group document access filtering can be plugged in cleanly.
- **Advisory Notice:** UI explicitly labels answers as AI-generated advisory guidance requiring verification against the official controlled SOP.
