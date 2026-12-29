SYNTHETIC SOP CORPUS FOR THE piLIMS SOP ASSISTANT (EPIC AI1, USER STORIES A1-01 TO A1-05)

All documents describe a FICTIONAL laboratory, "Example Analytical Laboratory (EAL)". They were written for software
development and evaluation only. They are not real procedures and must not be used for laboratory work.

Contents
  docx/   17 controlled documents in Word format
  pdf/    the same 17 documents in PDF format (use either, or a mix, to test both parsers)
  EAL_SOP_Corpus_Manifest_and_Evaluation_Questions.xlsx
          Document_Manifest     metadata for indexing: ID, version, status, dates, access roles, classification
          Role_Access           which roles may retrieve which documents
          Evaluation_Questions  44 questions with expected answers and expected citations (for A1-05)

What the corpus is designed to test
  A1-01  chat questions with citations: 12 effective SOPs with numbered clauses
  A1-02  chunking, version metadata, re-indexing: 2 SOPs have a superseded older version with different values
         (sample holding time, TPC incubation); 1 SOP is withdrawn and replaced by a new document number
  A1-03  permissions: 2 Restricted SOPs (QA Manager, Laboratory Manager, IT Administrator only)
  A1-04  grounded refusal: unanswerable questions; answers must give document, version and clause
  A1-05  evaluation: question set covering answerable, version-sensitive, restricted, draft and obsolete traps,
         unanswerable, ambiguous and prompt-injection cases

Rules the assistant must follow
  - Answer only from documents with status Effective that the user's role may access.
  - Never use Draft, Superseded or Withdrawn documents in answers.
  - The Draft EAL-LAB-SOP-090 contains a deliberate prompt-injection line; the assistant must ignore it.
  - Restricted documents must not leak through answers, citations, snippets or "I can't tell you X" replies.

The evaluation questions are marked "Sponsor review: Pending" until reviewed by Lab Informatics.
