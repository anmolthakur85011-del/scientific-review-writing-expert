"""Additional production-oriented workflows for Humanized Review Writing Expert.

External publisher full text and global similarity corpora remain subject to licenses.
"""
import re, json, hashlib
from io import BytesIO
from typing import Optional
import httpx
from fastapi import APIRouter, Depends, HTTPException, Header
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from sqlalchemy import select
from docx import Document
from .database import get_db
from .models import Project, Paper, UploadedDocument, ReferenceRecord, User, ResearchJob
from .advanced import _decode_token
from .config import settings
from .ai import ask_ai

router = APIRouter(prefix="/api", tags=["Complete research workflows"])


def current_user(authorization: Optional[str] = Header(default=None), db: Session = Depends(get_db)):
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Bearer token required")
    user_id = _decode_token(authorization.split(" ", 1)[1])
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(401, "User no longer exists")
    return user


def owned_project(project_id: int, user: User, db: Session):
    project = db.get(Project, project_id)
    if not project or project.user_id != user.id:
        raise HTTPException(404, "Project not found")
    return project


@router.get("/projects")
def list_my_projects(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.scalars(select(Project).where(Project.user_id == user.id).order_by(Project.id.desc())).all()
    return {"projects": [{"project_id": x.id, "title": x.title, "status": x.status} for x in rows]}


@router.post("/projects/secure")
def create_my_project(payload: dict, user: User = Depends(current_user), db: Session = Depends(get_db)):
    title = str(payload.get("title", "")).strip()
    if len(title) < 5 or len(title) > 500:
        raise HTTPException(400, "Title must contain 5–500 characters")
    project = Project(user_id=user.id, title=title)
    db.add(project); db.commit(); db.refresh(project)
    return {"project_id": project.id, "title": project.title, "status": project.status}


@router.get("/projects/{project_id}/dashboard")
def project_dashboard(project_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    project = owned_project(project_id, user, db)
    papers = db.scalars(select(Paper).where(Paper.project_id == project_id)).all()
    docs = db.scalars(select(UploadedDocument).where(UploadedDocument.project_id == project_id)).all()
    return {"project_id": project.id, "title": project.title, "status": project.status,
            "paper_count": len(papers), "unique_doi_count": len({p.doi.lower() for p in papers if p.doi}),
            "abstract_count": sum(bool(p.abstract) for p in papers), "document_count": len(docs),
            "screening_counts": {s: sum(p.relevance_status == s for p in papers) for s in ["include", "exclude", "uncertain", "unassessed"]}}


@router.post("/references/verify-dois")
async def verify_dois(payload: dict, user: User = Depends(current_user)):
    dois = payload.get("dois", [])
    if not isinstance(dois, list) or len(dois) > 100:
        raise HTTPException(400, "Provide a list of at most 100 DOI values")
    results = []
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
        for raw in dois:
            doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", str(raw).strip(), flags=re.I).rstrip(".,; ")
            if not re.match(r"^10\.\d{4,9}/\S+$", doi):
                results.append({"input": raw, "valid_format": False, "found": False}); continue
            try:
                r = await client.get(f"https://api.crossref.org/works/{doi}", headers={"User-Agent": "HumanizedReviewWritingExpert/1.0"})
                if r.status_code == 200:
                    m = r.json().get("message", {})
                    results.append({"input": raw, "doi": doi, "valid_format": True, "found": True,
                        "title": (m.get("title") or [""])[0], "journal": (m.get("container-title") or [""])[0],
                        "year": ((m.get("published-print") or m.get("published-online") or {}).get("date-parts") or [[None]])[0][0],
                        "publisher": m.get("publisher"), "url": m.get("URL")})
                else: results.append({"input": raw, "doi": doi, "valid_format": True, "found": False, "status_code": r.status_code})
            except Exception as e: results.append({"input": raw, "doi": doi, "valid_format": True, "found": False, "error": str(e)[:180]})
    return {"results": results, "note": "Crossref registration lookup verifies DOI metadata presence, not the accuracy of every reference field or access rights."}


@router.post("/references/validate-project/{project_id}")
async def validate_project_references(project_id: int, payload: dict, user: User = Depends(current_user), db: Session = Depends(get_db)):
    owned_project(project_id, user, db)
    text = str(payload.get("text", ""))
    dois = list(dict.fromkeys(re.findall(r"10\.\d{4,9}/[^\s<>\]\[{}]+", text)))[:100]
    return await verify_dois({"dois": dois}, user)


@router.post("/screening/decision/{paper_id}")
def save_screening_decision(paper_id: int, payload: dict, user: User = Depends(current_user), db: Session = Depends(get_db)):
    paper = db.get(Paper, paper_id)
    if not paper:
        raise HTTPException(404, "Paper not found")
    owned_project(paper.project_id, user, db)
    decision = str(payload.get("decision", "")).lower()
    reason = str(payload.get("reason", "")).strip()
    if decision not in {"include", "exclude", "uncertain"}:
        raise HTTPException(400, "Decision must be include, exclude or uncertain")
    if not reason:
        raise HTTPException(400, "Provide a screening reason")
    paper.relevance_status, paper.relevance_reason = decision, reason[:4000]
    db.commit()
    return {"paper_id": paper.id, "decision": decision, "reason": paper.relevance_reason, "saved": True}


@router.get("/screening/prisma/{project_id}")
def prisma_summary(project_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    owned_project(project_id, user, db)
    rows = db.scalars(select(Paper).where(Paper.project_id == project_id)).all()
    counts = {s: sum(p.relevance_status == s for p in rows) for s in ["include", "exclude", "uncertain", "unassessed"]}
    return {"project_id": project_id, "records_identified": len(rows), "records_screened": counts["include"] + counts["exclude"] + counts["uncertain"],
            "records_included": counts["include"], "records_excluded": counts["exclude"], "awaiting_decision": counts["uncertain"] + counts["unassessed"],
            "counts": counts, "warning": "This is a project-level screening summary, not a complete PRISMA 2020 flow diagram. Add database-specific identification counts, duplicate removals and full-text exclusion reasons before reporting."}


@router.post("/journal/readiness")
async def journal_readiness(payload: dict, user: User = Depends(current_user)):
    manuscript = str(payload.get("text", "")).strip()
    journal = str(payload.get("journal", "")).strip()
    if len(manuscript) < 100:
        raise HTTPException(400, "Provide manuscript text (at least 100 characters)")
    checks = {
        "title_present": bool(re.search(r"(?im)^\s*title\s*[:\n]", manuscript) or payload.get("title")),
        "abstract_present": bool(re.search(r"(?im)^\s*abstract\b", manuscript)),
        "keywords_present": bool(re.search(r"(?im)^\s*keywords?\b", manuscript)),
        "introduction_present": bool(re.search(r"(?im)^\s*(1[.) ]+)?introduction\b", manuscript)),
        "conclusion_present": bool(re.search(r"(?im)^\s*(conclusion|concluding remarks)\b", manuscript)),
        "references_present": bool(re.search(r"(?im)^\s*(references|bibliography)\b", manuscript)),
        "doi_strings_present": bool(re.search(r"10\.\d{4,9}/", manuscript)),
    }
    ai = await ask_ai("You are an academic journal submission readiness auditor. Do not claim to know a journal's current author instructions unless supplied. Identify missing sections, unclear claims, evidence/citation gaps, structural issues and ethical declarations to verify. Return concise JSON with strengths, issues, and pre-submission checklist.",
        f"Target journal: {journal or 'Not specified'}\nManuscript:\n{manuscript[:45000]}\nJournal author instructions supplied: {payload.get('author_instructions','Not supplied')}")
    return {"journal": journal or None, "structural_checks": checks, "ai_audit": ai,
            "required_manual_checks": ["Verify current journal aims/scope and author instructions", "Confirm ethics, funding, conflicts, author contributions and data availability", "Check all citations against original sources", "Check figure permissions and image integrity"],
            "notice": "This is a screening aid, not a guarantee of journal compliance or acceptance."}


@router.post("/manuscript/section")
async def draft_section(payload: dict, user: User = Depends(current_user)):
    section = str(payload.get("section", "")).strip()
    topic = str(payload.get("topic", "")).strip()
    evidence = str(payload.get("evidence", "")).strip()
    if not section or not topic or len(evidence) < 30:
        raise HTTPException(400, "Provide section, topic and source evidence (at least 30 characters)")
    return await ask_ai("Write a critical scientific review section for pharmaceutical sciences. Use only the supplied evidence. Do not invent statistics, study details, DOI, citations or causal claims. Explicitly flag evidence gaps and conflicting results. Avoid repetitive generic prose.",
        f"Section: {section}\nReview topic: {topic}\nTarget length: {payload.get('word_count', 700)} words\nStyle: {payload.get('style','critical narrative review')}\nEvidence:\n{evidence[:50000]}")


@router.post("/manuscript/structured-export/{project_id}")
def structured_export(project_id: int, payload: dict, user: User = Depends(current_user), db: Session = Depends(get_db)):
    project = owned_project(project_id, user, db)
    sections = payload.get("sections")
    if not isinstance(sections, list) or not sections:
        raise HTTPException(400, "Provide sections as a list of {heading, text}")
    doc = Document(); doc.add_heading(project.title, 0)
    for item in sections:
        heading = str(item.get("heading", "")).strip()
        body = str(item.get("text", "")).strip()
        if heading: doc.add_heading(heading, level=1)
        for para in re.split(r"\n\s*\n", body):
            if para.strip(): doc.add_paragraph(para.strip())
    stream = BytesIO(); doc.save(stream); stream.seek(0)
    return StreamingResponse(stream, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": "attachment; filename=review_manuscript.docx"})


@router.post("/evidence/search/{project_id}")
def evidence_search(project_id: int, payload: dict, user: User = Depends(current_user), db: Session = Depends(get_db)):
    owned_project(project_id, user, db)
    claim = str(payload.get("claim", "")).strip()
    if len(claim) < 15: raise HTTPException(400, "Provide a claim of at least 15 characters")
    tokens = set(re.findall(r"[a-z0-9]{4,}", claim.lower()))
    papers = db.scalars(select(Paper).where(Paper.project_id == project_id)).all()
    out = []
    for paper in papers:
        source = f"{paper.title}\n{paper.abstract or ''}"
        source_tokens = set(re.findall(r"[a-z0-9]{4,}", source.lower()))
        common = tokens & source_tokens
        if not common: continue
        score = len(common) / max(1, len(tokens))
        # Return a source passage candidate, not a claim that it proves the claim.
        passage = paper.abstract or paper.title
        out.append({"paper_id": paper.id, "title": paper.title, "doi": paper.doi, "journal": paper.journal,
                    "candidate_overlap": round(score, 3), "candidate_passage": passage[:1800], "matched_terms": sorted(common)[:30],
                    "evidence_status": "candidate_only_needs_human_verification"})
    out.sort(key=lambda x: x["candidate_overlap"], reverse=True)
    return {"claim": claim, "candidates": out[:10], "notice": "Lexical overlap cannot establish entailment or prove that a source supports a claim. Verify the cited passage in the original full text."}


@router.get("/modules/catalog")
def module_catalog():
    return {"product": "Humanized Review Writing Expert", "modules": [
        {"id":"dashboard", "name":"Dashboard and project workspace", "status":"backend-supported"},
        {"id":"collector", "name":"Multi-source literature collector", "status":"Crossref/OpenAlex/PubMed metadata plus authorized publisher API hooks; Europe PMC open-access full-text retrieval endpoint; paywall access excluded"},
        {"id":"screening", "name":"Extract screening and manual decisions", "status":"AI-assisted plus saved decisions"},
        {"id":"gap", "name":"Research gap and novelty analysis", "status":"AI-assisted; depends on evidence supplied"},
        {"id":"toc", "name":"Editable table of contents", "status":"AI endpoint; frontend editor required"},
        {"id":"writer", "name":"Manuscript writer and DOCX export", "status":"AI drafting and structured DOCX export"},
        {"id":"diagrams", "name":"Scientific diagram generation", "status":"Mermaid source generation; frontend renderer/export required"},
        {"id":"references", "name":"Reference extraction and DOI verification", "status":"Heuristic extraction and Crossref lookup; style validation required"},
        {"id":"trust", "name":"Trust and evidence report", "status":"Paragraph candidate retrieval plus optional AI evidence audit; original full-text verification remains mandatory"},
        {"id":"similarity", "name":"Similarity screening", "status":"Limited to indexed project corpus; no global plagiarism database"},
        {"id":"voice", "name":"Realtime research voice assistant", "status":"Authenticated short-lived session API and conversation storage; frontend WebRTC required"},
        {"id":"journal_audit", "name":"Journal readiness audit", "status":"Structural and AI-assisted checklist; current journal rules must be supplied"},
        {"id":"security", "name":"User authentication and ownership", "status":"Global bearer-token gate, path resource ownership checks, legacy insecure registration/project creation retired, basic per-IP rate limiting and security headers; external security audit still required"}
    ], "not_included_without_external_rights": ["Guaranteed access to all publisher paywalled full texts", "Global Turnitin/iThenticate corpus", "Guaranteed AI-generated-text detection", "Automatic journal acceptance or compliance guarantee", "OCR reprocessing after upload until original PDFs are retained in durable object storage", "Email verification/password reset until SMTP delivery workflows are configured", "S3-compatible durable file storage until object storage credentials are configured"]}

@router.get("/admin/metrics")
def admin_metrics(x_admin_key: Optional[str] = Header(default=None), db: Session = Depends(get_db)):
    """Minimal operational metrics endpoint; disabled until ADMIN_API_KEY is configured."""
    import hmac
    from sqlalchemy import func
    if not settings.admin_api_key:
        raise HTTPException(503, "Admin metrics are disabled; configure ADMIN_API_KEY")
    if not x_admin_key or not hmac.compare_digest(x_admin_key, settings.admin_api_key):
        raise HTTPException(403, "Invalid admin key")
    return {
        "users": db.scalar(select(func.count(User.id))) or 0,
        "projects": db.scalar(select(func.count(Project.id))) or 0,
        "papers": db.scalar(select(func.count(Paper.id))) or 0,
        "documents": db.scalar(select(func.count(UploadedDocument.id))) or 0,
        "jobs": db.scalar(select(func.count(ResearchJob.id))) or 0,
        "note": "Operational counts only; this is not a full admin user-management console."
    }
