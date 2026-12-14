"""Advanced workflow endpoints for Humanized Review Writing Expert.

These endpoints provide practical MVP functionality. They do not claim access to
licensed publisher full text or a universal plagiarism/AI-detection corpus.
"""
import hashlib, hmac, os, re, secrets, time, json
from difflib import SequenceMatcher
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Header, Request
from sqlalchemy.orm import Session
from sqlalchemy import select
from docx import Document
from pypdf import PdfReader
from io import BytesIO
from .database import get_db
from .models import Project, Paper, User, UploadedDocument, ReferenceRecord
from .ai import ask_ai
from .config import settings

router = APIRouter(prefix="/api", tags=["Advanced research workflow"])

# Lightweight signed bearer tokens using the Python standard library.
_SECRET = settings.auth_secret or "CHANGE_THIS_AUTH_SECRET_BEFORE_DEPLOYMENT"
def _hash_password(password: str, salt: Optional[bytes] = None):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 310000)
    return salt.hex() + "$" + digest.hex()
def _verify_password(password: str, stored: str):
    try:
        salt_hex, digest_hex = stored.split("$", 1)
        test = _hash_password(password, bytes.fromhex(salt_hex)).split("$", 1)[1]
        return hmac.compare_digest(test, digest_hex)
    except Exception:
        return False
def _token(user_id: int):
    payload = f"{user_id}:{int(time.time()) + 86400}"
    sig = hmac.new(_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return payload + "." + sig
def _decode_token(token: str):
    try:
        payload, sig = token.rsplit(".", 1)
        expected = hmac.new(_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected): raise ValueError()
        uid, exp = payload.split(":")
        if int(exp) < int(time.time()): raise ValueError()
        return int(uid)
    except Exception:
        raise HTTPException(401, "Invalid or expired access token")

@router.post("/auth/signup")
def signup(payload: dict, db: Session = Depends(get_db)):
    name, email, password = str(payload.get("name", "")).strip(), str(payload.get("email", "")).lower().strip(), str(payload.get("password", ""))
    if len(name) < 1 or "@" not in email or len(password) < 10:
        raise HTTPException(400, "Provide name, valid email and password of at least 10 characters")
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(409, "Email already registered")
    user = User(name=name, email=email, institution=str(payload.get("institution", "")).strip(), password_hash=_hash_password(password))
    db.add(user); db.commit(); db.refresh(user)
    return {"access_token": _token(user.id), "token_type": "bearer", "user_id": user.id, "expires_in": 86400}

@router.post("/auth/login")
def login(payload: dict, db: Session = Depends(get_db)):
    email = str(payload.get("email", "")).lower().strip(); password = str(payload.get("password", ""))
    user = db.scalar(select(User).where(User.email == email))
    if not user or not user.password_hash or not _verify_password(password, user.password_hash):
        raise HTTPException(401, "Incorrect email or password")
    return {"access_token": _token(user.id), "token_type": "bearer", "user_id": user.id, "expires_in": 86400}

@router.get("/auth/me")
def me(authorization: Optional[str] = Header(default=None), db: Session = Depends(get_db)):
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Bearer token required")
    user_id = _decode_token(authorization.split(" ", 1)[1]); user = db.get(User, user_id)
    if not user: raise HTTPException(401, "User no longer exists")
    return {"user_id": user.id, "name": user.name, "email": user.email, "institution": user.institution}

def _extract_text(filename: str, raw: bytes):
    ext = filename.lower().rsplit(".", 1)[-1]
    if ext == "pdf":
        reader = PdfReader(BytesIO(raw))
        extracted = "\n".join(page.extract_text() or "" for page in reader.pages)
        if extracted.strip(): return extracted
        # Optional OCR fallback for image-only/scanned PDFs. Requires Tesseract and Poppler on the host.
        try:
            from pdf2image import convert_from_bytes
            import pytesseract
            pages = convert_from_bytes(raw, dpi=250, fmt="png")
            return "\n".join(pytesseract.image_to_string(page) for page in pages)
        except ImportError:
            raise HTTPException(422, "Scanned PDF detected. Install pytesseract + pdf2image and the Tesseract/Poppler system binaries to enable OCR.")
        except Exception as exc:
            raise HTTPException(422, f"PDF OCR could not process this file: {str(exc)[:180]}")
    if ext == "docx":
        doc = Document(BytesIO(raw)); return "\n".join(p.text for p in doc.paragraphs)
    if ext == "txt": return raw.decode("utf-8", errors="replace")
    raise HTTPException(415, "Only PDF, DOCX and TXT files are supported")

@router.post("/documents/upload")
async def upload_document(request: Request, project_id: int = Form(...), file: UploadFile = File(...), db: Session = Depends(get_db)):
    project = db.get(Project, project_id)
    if not project or project.user_id != getattr(request.state, "user_id", None): raise HTTPException(404, "Project not found")
    raw = await file.read()
    if len(raw) > settings.upload_max_mb * 1024 * 1024: raise HTTPException(413, f"Maximum upload size is {settings.upload_max_mb} MB")
    extracted = _extract_text(file.filename or "upload.txt", raw)
    if not extracted.strip(): raise HTTPException(422, "No extractable text found; scanned PDFs need OCR first")
    doc = UploadedDocument(project_id=project_id, filename=(file.filename or "upload")[:255], file_type=(file.filename or "").split(".")[-1].lower(), extracted_text=extracted[:2_000_000])
    db.add(doc); db.commit(); db.refresh(doc)
    return {"document_id": doc.id, "project_id": project_id, "filename": doc.filename, "characters_extracted": len(extracted), "status": "text_extracted", "note": "Text extraction completed. Scanned PDFs use optional OCR fallback when Tesseract and Poppler are installed; tables and complex layouts still need manual checking."}

@router.get("/documents/{document_id}")
def get_document(document_id: int, db: Session = Depends(get_db)):
    d = db.get(UploadedDocument, document_id)
    if not d: raise HTTPException(404, "Document not found")
    return {"document_id": d.id, "project_id": d.project_id, "filename": d.filename, "text": d.extracted_text}

@router.post("/references/extract/{document_id}")
async def extract_references(document_id: int, request: Request, style: str = "Vancouver", db: Session = Depends(get_db)):
    d = db.get(UploadedDocument, document_id)
    project = db.get(Project, d.project_id) if d else None
    if not d or not project or project.user_id != getattr(request.state, "user_id", None): raise HTTPException(404, "Document not found")
    text = d.extracted_text
    # Heuristic extraction around a References/Bibliography heading; AI can normalize after extraction.
    match = re.search(r"(?im)^\s*(references|bibliography|literature cited)\s*$", text)
    section = text[match.end():] if match else text[-50000:]
    chunks = re.split(r"\n\s*(?=\[?\d{1,3}[\].)]?\s+|[A-Z][A-Za-z'’-]+,\s+[A-Z])", section)
    candidates = [re.sub(r"\s+", " ", x).strip() for x in chunks if len(x.strip()) > 35 and (re.search(r"\b(19|20)\d{2}\b", x) or "doi" in x.lower() or "https://" in x.lower())]
    # Save unique raw references; preserve source text instead of silently fabricating fields.
    saved = 0
    for raw in candidates[:1000]:
        exists = db.scalar(select(ReferenceRecord).where(ReferenceRecord.document_id == d.id, ReferenceRecord.raw_reference == raw))
        if not exists:
            db.add(ReferenceRecord(document_id=d.id, raw_reference=raw, formatted_reference=raw, style=style)); saved += 1
    db.commit()
    refs = db.scalars(select(ReferenceRecord).where(ReferenceRecord.document_id == d.id)).all()
    return {"document_id": d.id, "style": style, "references_found": len(refs), "new_references_saved": saved,
            "references": [{"id": r.id, "raw": r.raw_reference, "formatted": r.formatted_reference, "doi": re.search(r"10\.\d{4,9}/\S+", r.raw_reference).group(0).rstrip(".,") if re.search(r"10\.\d{4,9}/\S+", r.raw_reference) else None} for r in refs],
            "warning": "Extraction is heuristic. Verify author order, titles, page ranges and DOI before submission; formatting is not yet a validated CSL implementation."}

@router.post("/references/format/{document_id}")
async def format_references(document_id: int, payload: dict, request: Request, db: Session = Depends(get_db)):
    d = db.get(UploadedDocument, document_id)
    project = db.get(Project, d.project_id) if d else None
    if not d or not project or project.user_id != getattr(request.state, "user_id", None): raise HTTPException(404, "Document not found")
    style = str(payload.get("style", "Vancouver"))
    if style.lower() not in {"vancouver", "apa", "harvard", "ieee"}: raise HTTPException(400, "Supported styles: Vancouver, APA, Harvard, IEEE")
    refs = db.scalars(select(ReferenceRecord).where(ReferenceRecord.document_id == document_id)).all()
    if not refs: raise HTTPException(404, "No extracted references; run extraction first")
    ai = await ask_ai("You are a careful bibliographic editor. Reformat only supplied references. Do not invent missing fields. Preserve uncertainty with [information missing]. Return a numbered list.", f"Format these references in {style} style:\n" + "\n".join(r.raw_reference for r in refs))
    if ai.get("available"):
        # Keep AI result as a suggested output; raw reference records remain intact for audit.
        return {"document_id": document_id, "style": style, "formatted_suggestions": ai["text"], "verification_required": True}
    return {"available": False, "message": "Configure OPENAI_API_KEY for assisted formatting", "raw_references": [r.raw_reference for r in refs]}

@router.post("/diagrams/generate")
async def generate_diagram(payload: dict):
    topic = str(payload.get("topic", "")).strip(); kind = str(payload.get("kind", "flowchart"))
    if len(topic) < 5: raise HTTPException(400, "Provide a specific scientific diagram topic")
    prompt = f"Create a scientifically accurate Mermaid {kind} diagram for: {topic}. Return ONLY Mermaid source code, no markdown fences. Use simple node IDs and valid Mermaid syntax. If scientific details are uncertain, label them as proposed/hypothetical."
    result = await ask_ai("You generate clear scientific diagrams. Never invent experimental data or claim unsupported mechanisms.", prompt)
    if not result.get("available"): return result
    code = re.sub(r"^```(?:mermaid)?\s*|\s*```$", "", result["text"].strip(), flags=re.I)
    return {"topic": topic, "kind": kind, "mermaid": code, "rendering": "Render Mermaid in the frontend and export SVG/PNG/JPG there.", "review_required": True}

@router.post("/trust-report/{project_id}")
async def trust_report(project_id: int, payload: dict, request: Request, db: Session = Depends(get_db)):
    project = db.get(Project, project_id)
    if not project or project.user_id != getattr(request.state, "user_id", None): raise HTTPException(404, "Project not found")
    text = str(payload.get("text", "")).strip()
    if not text and payload.get("document_id"):
        doc = db.get(UploadedDocument, int(payload["document_id"]))
        if not doc or doc.project_id != project_id: raise HTTPException(404, "Document not found for this project")
        text = doc.extracted_text
    if not text: raise HTTPException(400, "Provide manuscript text or document_id")
    papers = db.scalars(select(Paper).where(Paper.project_id == project_id)).all()
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    report = []
    for idx, para in enumerate(paras, 1):
        terms = set(re.findall(r"[a-zA-Z]{4,}", para.lower()))
        matches = []
        for paper in papers:
            source_text = f"{paper.title} {paper.abstract or ''}".lower()
            source_terms = set(re.findall(r"[a-zA-Z]{4,}", source_text))
            overlap = len(terms & source_terms) / max(1, len(terms))
            if overlap >= 0.12:
                matches.append({"paper_id": paper.id, "title": paper.title, "doi": paper.doi, "overlap_ratio": round(overlap, 3), "evidence_available": bool(paper.abstract), "candidate_passage": (paper.abstract or "")[:1800]})
        matches.sort(key=lambda x: x["overlap_ratio"], reverse=True)
        report.append({"paragraph": idx, "claim_excerpt": para[:500], "candidate_sources": matches[:5], "status": "candidate_evidence_found" if matches else "no_matching_project_source", "human_verification_required": True})
    # AI audit evaluates only the retrieved candidate abstracts and must not be treated as proof.
    audit_input = json.dumps({"paragraphs": report[:40]}, ensure_ascii=False)[:45000]
    audit = await ask_ai(
        "You are a cautious evidence-auditing assistant. For each manuscript paragraph, assess only the candidate abstract text supplied. Return structured JSON with paragraph number, assessment (potentially_supported, contradicted_or_conflicting, insufficient_evidence), rationale, and exact candidate source DOI/title. Never claim proof or invent quotations. If abstracts are insufficient, say so.",
        audit_input)
    return {"project_id": project_id, "paragraphs_checked": len(report), "sources_in_project": len(papers), "paragraph_results": report,
            "ai_evidence_audit": audit, "limitations": "Lexical matching and AI assessment are candidate aids, not proof of entailment. Confirm each claim in the original full text and record exact page/section passages; AI assessments can be wrong."}

@router.post("/plagiarism/check/{project_id}")
async def similarity_check(project_id: int, payload: dict, request: Request, db: Session = Depends(get_db)):
    project = db.get(Project, project_id)
    if not project or project.user_id != getattr(request.state, "user_id", None): raise HTTPException(404, "Project not found")
    text = str(payload.get("text", "")).strip()
    if not text and payload.get("document_id"):
        d = db.get(UploadedDocument, int(payload["document_id"]))
        if not d or d.project_id != project_id: raise HTTPException(404, "Document not found")
        text = d.extracted_text
    if not text: raise HTTPException(400, "Provide text or document_id")
    sources = db.scalars(select(Paper).where(Paper.project_id == project_id)).all()
    paragraphs = [x.strip() for x in re.split(r"\n\s*\n", text) if len(x.strip()) > 40]
    matches = []
    for i, para in enumerate(paragraphs, 1):
        for paper in sources:
            source = (paper.abstract or "").strip()
            if len(source) < 50: continue
            norm_para = re.sub(r"\W+", " ", para.lower()).strip()
            norm_source = re.sub(r"\W+", " ", source.lower()).strip()
            ratio = SequenceMatcher(None, norm_para, norm_source).ratio()
            p_words = norm_para.split(); s_words = norm_source.split()
            p_shingles = {" ".join(p_words[j:j+5]) for j in range(max(0, len(p_words)-4))}
            s_shingles = {" ".join(s_words[j:j+5]) for j in range(max(0, len(s_words)-4))}
            jaccard = len(p_shingles & s_shingles) / max(1, len(p_shingles | s_shingles))
            score = max(ratio, jaccard)
            if score >= 0.18:
                matches.append({"paragraph": i, "similarity_to_indexed_abstract": round(score * 100, 1), "paper_title": paper.title, "doi": paper.doi, "method": "character_sequence_and_5word_shingles"})
    matches.sort(key=lambda x: x["similarity_to_indexed_abstract"], reverse=True)
    return {"project_id": project_id, "corpus_scope": "Only abstracts stored in this project", "paragraphs_checked": len(paragraphs), "candidate_matches": matches[:100],
            "similarity_percent": None, "ai_generated_probability": None,
            "notice": "This is a limited internal similarity scan, not a global plagiarism check. No AI-generated probability is reported because reliable AI-text detection cannot be inferred from text alone. It is not Turnitin or iThenticate."}

@router.get("/frontend/config")
def frontend_config():
    return {"api_base_path": "/api", "auth": {"signup": "/api/auth/signup", "login": "/api/auth/login", "me": "/api/auth/me"},
            "uploads": {"endpoint": "/api/documents/upload", "accepted": ["pdf", "docx", "txt"], "max_mb": settings.upload_max_mb},
            "voice": {"session": "/api/voice/session", "transport": "WebRTC"}, "docs": "/docs"}

@router.post("/manuscript/export/{project_id}")
def export_manuscript(project_id: int, payload: dict, request: Request, db: Session = Depends(get_db)):
    """Create a DOCX from approved manuscript text supplied by the frontend."""
    from docx import Document as DocxDocument
    from fastapi.responses import StreamingResponse
    from io import BytesIO
    project = db.get(Project, project_id)
    if not project or project.user_id != getattr(request.state, "user_id", None): raise HTTPException(404, "Project not found")
    manuscript = str(payload.get("text", "")).strip()
    if not manuscript: raise HTTPException(400, "Provide manuscript text")
    doc = DocxDocument(); doc.add_heading(project.title, 0)
    for block in re.split(r"\n\s*\n", manuscript):
        if block.strip(): doc.add_paragraph(block.strip())
    stream = BytesIO(); doc.save(stream); stream.seek(0)
    filename = re.sub(r"[^A-Za-z0-9_-]+", "_", project.title)[:70] + "_manuscript.docx"
    return StreamingResponse(stream, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document", headers={"Content-Disposition": f'attachment; filename="{filename}"'})
