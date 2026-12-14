# Humanized Review Writing Expert — Integrated Backend

FastAPI backend for the fixed 10-screen pharmaceutical/scientific review workflow. This package integrates authentication, project ownership checks, multi-source metadata collection, screening, evidence/gap analysis, TOC and manuscript drafting, reference workflows, DOCX export, trust auditing, similarity screening, diagrams, voice-session issuance, persistent AI jobs, DOI verification and open-access full-text retrieval.

## Local setup

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
alembic upgrade head
uvicorn app.main:app --reload
```

API docs: `http://127.0.0.1:8000/docs`

## Required configuration

- `OPENAI_API_KEY`: AI screening, gap analysis, TOC, manuscript, evidence audit and voice sessions.
- `AUTH_SECRET`: unique random secret, at least 32 characters in production.
- `DATABASE_URL`: PostgreSQL in production; SQLite is for local development only.
- `FRONTEND_ORIGIN`: exact frontend origin(s), comma-separated; wildcard CORS is rejected in production.

Optional: Elsevier/Scopus, Springer Nature, OpenAlex, Wiley TDM, SMTP and S3-compatible object storage keys. Never expose provider secrets in frontend code or commit `.env`.

## Security changes

- Bearer authentication is required for protected `/api/*` endpoints.
- Resource ownership is checked for project-, document-, paper- and voice-conversation-scoped operations.
- Legacy profile-only `/api/auth/register` and insecure user-ID-based `POST /api/projects` are retired; use `/api/auth/signup`, `/api/auth/login`, and `/api/projects/secure`.
- Basic per-IP rate limiting, no-store API responses and security headers are enabled.
- Production startup rejects weak/default auth secrets, wildcard CORS and SQLite.
- Admin metrics are disabled unless `ADMIN_API_KEY` is configured; use the `X-Admin-Key` header in addition to bearer authentication.

The in-memory rate limiter is suitable only for a single application instance. Production multi-instance deployment should move rate limiting to Redis/API gateway. Tokens are signed, expire after 24 hours, and currently have no refresh/revocation or MFA workflow.

## Main API groups

- Auth: `/api/auth/signup`, `/api/auth/login`, `/api/auth/me`
- Projects: `/api/projects`, `/api/projects/secure`, `/api/projects/{id}/dashboard`
- Literature: `/api/papers/collect`, `/api/projects/{id}/papers`, `/api/papers/fulltext/{paper_id}`
- Screening: `/api/screening/{project_id}`, `/api/screening/decision/{paper_id}`, `/api/screening/prisma/{project_id}`
- AI research: `/api/ai/gap-analysis`, `/api/ai/toc`, `/api/ai/manuscript`, `/api/manuscript/section`
- Persistent AI jobs: `POST /api/projects/{id}/jobs`, `GET /api/jobs/{job_id}`
- Documents: `/api/documents/upload`, `/api/documents/{id}`, `/api/documents/ocr/{id}`
- References: `/api/references/extract/{document_id}`, `/api/references/format/{document_id}`, `/api/references/verify-dois`, `/api/references/validate-project/{project_id}`
- Manuscript: `/api/manuscript/export/{project_id}`, `/api/manuscript/structured-export/{project_id}`
- Evidence/trust: `/api/evidence/search/{project_id}`, `/api/trust-report/{project_id}`
- Similarity: `/api/plagiarism/check/{project_id}`
- Diagrams: `/api/diagrams/generate`
- Voice: `/api/voice/session`, `/api/voice/conversations/{conversation_id}`
- Journal audit: `/api/journal/readiness`
- Admin: `/api/admin/metrics` (optional key required)

## Important limitations — no false claims

1. Publisher metadata integrations do not grant full-text access. Full text is retrieved from Europe PMC only when an open-access PMC copy is available. Other sources require lawful open access, institutional subscriptions or licensed TDM/API rights; there is no paywall bypass.
2. OCR is an optional upload-time fallback for scanned PDFs. It requires Tesseract and Poppler system binaries in addition to the Python packages. Original uploads are not retained for later re-OCR in this version.
3. Persistent AI jobs are tracked in the database and run as FastAPI background tasks. For robust multi-worker/long-running production workloads, configure Redis + Celery/RQ or a managed task queue.
4. Trust Report combines lexical candidate retrieval with optional AI assessment of available abstracts. Neither proves that a cited source supports a claim. Verify original full text and record exact passages/page/section references.
5. Similarity checking compares only against the project's collected abstracts. It is not a global plagiarism service and does not produce a reliable AI-authorship probability. Turnitin/iThenticate or another licensed corpus requires a separate contract and integration.
6. Diagram generation returns Mermaid source. The locked frontend must render Mermaid and export JPG/PNG; server-side image rendering is not bundled.
7. Voice endpoints issue short-lived realtime credentials and store transcripts. Browser microphone/speaker WebRTC integration remains frontend work; provider usage may incur charges.
8. Reference extraction is heuristic; reference formatting needs verification against original sources and the journal's current instructions.
9. Email verification/password reset requires a configured SMTP delivery workflow; SMTP settings are reserved but these flows are not yet implemented. S3-compatible storage settings are reserved; this version does not yet use remote object storage.
10. Journal readiness is an audit aid, not a guarantee of compliance or acceptance. Human scientific and editorial review remains mandatory.
11. Before public launch, complete external security testing, Redis-based rate limiting, token revocation/refresh, email verification/password reset, durable object storage, malware scanning, retention/deletion controls, monitoring, backups and a privacy/legal review.

## Deployment

Render configuration runs `alembic upgrade head` during build. Set `DATABASE_URL`, `FRONTEND_ORIGIN`, `OPENAI_API_KEY`, and a strong `AUTH_SECRET` in the host dashboard. Add publisher API keys only when you have valid entitlements. Use a managed PostgreSQL database; do not rely on ephemeral local disk for production data.

## Tests

```bash
python -m compileall -q app migrations
alembic upgrade head
```
