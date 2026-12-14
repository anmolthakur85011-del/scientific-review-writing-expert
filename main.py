from fastapi import FastAPI, Depends, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from sqlalchemy import select, func
from .config import settings
from .database import Base, engine, get_db
from .models import User, Project, Paper, VoiceConversation, VoiceMessage
from .schemas import RegisterIn, ProjectIn, SearchIn, AIRequest
from .research import collect_literature, publisher_search_links
from .ai import ask_ai
from .advanced import router as advanced_router
from .complete import router as complete_router
from .security import SecurityMiddleware
from .addons import router as addons_router
from sqlalchemy import inspect, text
import httpx

# Small backward-compatible SQLite migration for existing MVP databases.
try:
    if "users" in inspect(engine).get_table_names():
        cols = [c["name"] for c in inspect(engine).get_columns("users")]
        if "password_hash" not in cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE users ADD COLUMN password_hash VARCHAR(300)"))
except Exception:
    pass
app = FastAPI(title=settings.app_name, version="0.2.0",
              description="Backend API for the Humanized Review Writing Expert research workflow.")
origins = ["*"] if settings.frontend_origin == "*" else [x.strip() for x in settings.frontend_origin.split(",")]
app.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=False,
                   allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"], allow_headers=["Authorization", "Content-Type"])
app.add_middleware(SecurityMiddleware)
app.include_router(advanced_router)
app.include_router(complete_router)
app.include_router(addons_router)


@app.on_event("startup")
def production_configuration_guard():
    if settings.app_env.lower() == "production":
        if len(settings.auth_secret) < 32 or settings.auth_secret == "CHANGE_THIS_AUTH_SECRET_BEFORE_DEPLOYMENT":
            raise RuntimeError("Production requires a unique AUTH_SECRET of at least 32 characters")
        if settings.frontend_origin.strip() == "*":
            raise RuntimeError("Production requires an explicit FRONTEND_ORIGIN; wildcard CORS is disabled")
        if settings.database_url.startswith("sqlite"):
            raise RuntimeError("Production requires persistent PostgreSQL DATABASE_URL; SQLite is for local development only")

@app.get("/")
def root():
    return {"service": settings.app_name, "status": "running", "docs": "/docs"}

@app.get("/api/health")
def health():
    try:
        with engine.connect() as conn: conn.execute(text("SELECT 1"))
        return {"status":"ok","database":"connected"}
    except Exception:
        raise HTTPException(503, "Database unavailable")

@app.post("/api/auth/register")
def register(data: dict):
    raise HTTPException(410, "Use /api/auth/signup with a password")

@app.post("/api/projects")
def create_project(data: dict):
    raise HTTPException(410, "Use /api/projects/secure with bearer authentication")

@app.get("/api/projects/{project_id}")
def get_project(project_id: int, request: Request, db: Session = Depends(get_db)):
    p = db.get(Project, project_id)
    if not p or p.user_id != getattr(request.state, "user_id", None): raise HTTPException(404, "Project not found")
    return {"project_id":p.id,"user_id":p.user_id,"title":p.title,"status":p.status}

@app.post("/api/papers/collect")
async def collect(data: SearchIn, request: Request, db: Session = Depends(get_db)):
    project = db.get(Project, data.project_id)
    if not project or project.user_id != getattr(request.state, "user_id", None): raise HTTPException(404, "Project not found")
    query = (data.query or project.title).strip()
    papers, errors, source_counts = await collect_literature(query, data.max_results)
    saved = 0
    for item in papers:
        normalized_title = " ".join((item.get("title") or "").lower().split())
        exists = None
        if item.get("doi"):
            exists = db.scalar(select(Paper).where(Paper.project_id == project.id, func.lower(Paper.doi) == item["doi"].lower()))
        if not exists and normalized_title:
            exists = db.scalar(select(Paper).where(Paper.project_id == project.id, func.lower(Paper.title) == normalized_title))
        if exists: continue
        db.add(Paper(project_id=project.id, **item)); saved += 1
    project.status = "papers_collected"
    db.commit()
    return {"project_id":project.id,"query":query,"new_records_saved":saved,
            "total_records":db.query(Paper).filter(Paper.project_id==project.id).count(),
            "papers":papers,"source_errors":errors,"source_counts":source_counts,
            "sources_used":["Crossref","OpenAlex","PubMed","Taylor & Francis","Wiley","SAGE","Oxford University Press","Cambridge University Press","American Chemical Society","Royal Society of Chemistry","IEEE","BMJ"] + (["Scopus","ScienceDirect"] if settings.elsevier_api_key else []) + (["Springer Nature / Nature"] if settings.springer_nature_api_key else []),
            "publisher_search_links":publisher_search_links(query),
            "not_configured_sources":[name for name, enabled in [("Scopus", bool(settings.elsevier_api_key)), ("ScienceDirect", bool(settings.elsevier_api_key)), ("Springer Nature / Nature", bool(settings.springer_nature_api_key))] if not enabled],
            "note":"Metadata is aggregated from Crossref, OpenAlex, PubMed and publisher DOI-prefix searches, with optional authorized Scopus, ScienceDirect and Springer Nature APIs. Publisher links open the publisher's own search page. Full text is returned only where open access, subscription and API/TDM rights permit it."}

@app.get("/api/projects/{project_id}/papers")
def list_papers(project_id: int, request: Request, db: Session = Depends(get_db)):
    project = db.get(Project, project_id)
    if not project or project.user_id != getattr(request.state, "user_id", None): raise HTTPException(404, "Project not found")
    rows = db.scalars(select(Paper).where(Paper.project_id==project_id).order_by(Paper.year.desc())).all()
    return {"count":len(rows),"papers":[{"id":p.id,"title":p.title,"doi":p.doi,"journal":p.journal,
        "publisher":p.publisher,"year":p.year,"abstract":p.abstract,"source":p.source,"url":p.url,
        "relevance_status":p.relevance_status,"relevance_reason":p.relevance_reason} for p in rows]}

@app.post("/api/screening/{project_id}")
async def screen(project_id: int, request: Request, db: Session = Depends(get_db)):
    project = db.get(Project, project_id)
    if not project or project.user_id != getattr(request.state, "user_id", None): raise HTTPException(404, "Project not found")
    papers = db.scalars(select(Paper).where(Paper.project_id==project_id)).all()
    system = "You are a cautious pharmaceutical literature screening assistant. Do not invent evidence. If abstract is absent, mark insufficient information. Return JSON array with paper_id, decision (include/exclude/uncertain), reason, evidence_basis."
    content = "\n".join([f"paper_id={p.id}; title={p.title}; abstract={p.abstract or '[ABSTRACT NOT AVAILABLE]'}" for p in papers])
    result = await ask_ai(system, f"Review question: {project.title}\nScreen these records:\n{content}")
    if not result.get("available"): return result
    return {"project_id":project_id,"screening_result":result["text"],"records_considered":len(papers),
            "warning":"Human review is required; metadata-only records cannot be treated as full-text screened."}

@app.post("/api/ai/gap-analysis")
async def gap_analysis(data: AIRequest, request: Request, db: Session = Depends(get_db)):
    p = db.get(Project, data.project_id)
    if not p or p.user_id != getattr(request.state, "user_id", None): raise HTTPException(404,"Project not found")
    papers = db.scalars(select(Paper).where(Paper.project_id==p.id)).all()
    material = data.content or "\n".join(f"{x.title} | DOI:{x.doi} | Abstract:{x.abstract or 'Unavailable'}" for x in papers)
    return await ask_ai("Act as a critical pharmaceutical sciences review analyst. Separate evidence-backed findings from hypotheses. Never fabricate citations or research gaps.", f"Review title: {p.title}\nAnalyze this supplied evidence and identify supported gaps, contradictory findings, limitations, and cautious novelty hypotheses. Cite only supplied DOI/title data.\n{material}")

@app.post("/api/ai/toc")
async def generate_toc(data: AIRequest, request: Request, db: Session = Depends(get_db)):
    p = db.get(Project, data.project_id)
    if not p or p.user_id != getattr(request.state, "user_id", None): raise HTTPException(404,"Project not found")
    return await ask_ai("You are an academic review-article outline designer for pharmaceutical sciences. Produce a hierarchical, critical, non-repetitive Q1-journal-style outline.", f"Review title: {p.title}\nInstructions: {data.instruction or 'Create a detailed review outline.'}")

@app.post("/api/ai/manuscript")
async def manuscript(data: AIRequest, request: Request, db: Session = Depends(get_db)):
    p = db.get(Project, data.project_id)
    if not p or p.user_id != getattr(request.state, "user_id", None): raise HTTPException(404,"Project not found")
    if not data.content: raise HTTPException(400,"Provide the approved table of contents and source evidence in content.")
    return await ask_ai("You are a scientific review writing assistant. Write critically, distinguish evidence from interpretation, do not fabricate references or data, and use DOI citations only when supplied.", f"Title: {p.title}\nInstructions: {data.instruction or 'Draft the review sections.'}\nApproved outline and evidence:\n{data.content}")



def build_voice_instructions(project, papers):
    project_title = project.title if project else "No active review project selected"
    paper_context = "\n".join(
        f"- {p.title} | DOI: {p.doi or 'not supplied'} | Journal: {p.journal or 'not supplied'} | Year: {p.year or 'unknown'} | Abstract: {(p.abstract or 'not available')[:1200]}"
        for p in papers[:20]
    ) or "No papers have been collected for this project yet."
    return f"""You are Research Voice Assistant inside Humanized Review Writing Expert.
Speak naturally and conversationally. Support Hindi, English and Hinglish; respond in the language the user uses.
You are broadly helpful, with special strength in pharmaceutical sciences, pharmaceutics, drug delivery,
research methodology, literature review planning, critical appraisal, statistics and scientific writing.
Current review project: {project_title}
Available project paper metadata and abstracts (not necessarily full text):
{paper_context}
Rules: Never invent papers, DOI numbers, quotations, experimental results, or citations. Clearly say when
source information is unavailable. Distinguish established evidence, interpretation and hypotheses.
For medical or experimental safety decisions, explain limitations and encourage appropriate expert review.
Be concise by default, explain step by step when asked, and ask one clarifying question only when essential.
Do not claim to have read full text when only metadata/abstract is supplied."""


@app.post("/api/voice/session")
async def create_voice_session(payload: dict, request: Request, db: Session = Depends(get_db)):
    """Mint a short-lived browser token. The permanent API key stays on this server."""
    if not settings.openai_api_key:
        raise HTTPException(503, "Voice AI is not configured. Set OPENAI_API_KEY on the backend host.")
    project_id = payload.get("project_id")
    user_id = getattr(request.state, "user_id", None)
    project = db.get(Project, int(project_id)) if project_id is not None else None
    if project_id is not None and (not project or project.user_id != user_id):
        raise HTTPException(404, "Project not found")
    papers = db.scalars(select(Paper).where(Paper.project_id == project.id).order_by(Paper.year.desc()).limit(20)).all() if project else []
    instructions = build_voice_instructions(project, papers)
    body = {
        "expires_after": {"anchor": "created_at", "seconds": 600},
        "session": {
            "type": "realtime",
            "model": settings.openai_realtime_model,
            "instructions": instructions,
            "audio": {
                "input": {"turn_detection": {"type": "server_vad"}, "noise_reduction": {"type": "near_field"}},
                "output": {"voice": settings.voice_name}
            }
        }
    }
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(
                settings.openai_base_url.rstrip("/") + "/realtime/client_secrets",
                headers={"Authorization": f"Bearer {settings.openai_api_key}", "Content-Type": "application/json"},
                json=body
            )
        if response.is_error:
            detail = response.text[:1000]
            raise HTTPException(response.status_code, f"Realtime provider error: {detail}")
        token_data = response.json()
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"Could not create voice session: {str(exc)}")
    conversation = VoiceConversation(project_id=project.id if project else None, user_id=int(user_id) if user_id is not None else None, title=(project.title[:490] if project else "Voice conversation"), provider_session_id=(token_data.get("session") or {}).get("id", ""))
    db.add(conversation); db.commit(); db.refresh(conversation)
    return {
        "conversation_id": conversation.id,
        "client_secret": token_data.get("value"),
        "expires_at": token_data.get("expires_at"),
        "session": token_data.get("session"),
        "connection": {"transport": "WebRTC", "client_endpoint": "https://api.openai.com/v1/realtime/calls"},
        "instructions": "Use the short-lived client_secret in the browser only. Never expose OPENAI_API_KEY.",
    }


@app.post("/api/voice/conversations/{conversation_id}/messages")
def save_voice_message(conversation_id: int, payload: dict, db: Session = Depends(get_db)):
    conversation = db.get(VoiceConversation, conversation_id)
    if not conversation:
        raise HTTPException(404, "Voice conversation not found")
    role = str(payload.get("role", "")).lower().strip()
    content = str(payload.get("content", "")).strip()
    if role not in {"user", "assistant"}:
        raise HTTPException(400, "role must be user or assistant")
    if not content or len(content) > 30000:
        raise HTTPException(400, "content must contain 1 to 30000 characters")
    message = VoiceMessage(conversation_id=conversation_id, role=role, content=content)
    db.add(message); db.commit(); db.refresh(message)
    return {"message_id": message.id, "conversation_id": conversation_id, "role": role, "saved": True}


@app.get("/api/voice/conversations/{conversation_id}")
def get_voice_conversation(conversation_id: int, db: Session = Depends(get_db)):
    conversation = db.get(VoiceConversation, conversation_id)
    if not conversation:
        raise HTTPException(404, "Voice conversation not found")
    messages = db.scalars(select(VoiceMessage).where(VoiceMessage.conversation_id == conversation_id).order_by(VoiceMessage.id)).all()
    return {"conversation_id": conversation.id, "project_id": conversation.project_id, "title": conversation.title,
            "messages": [{"id": m.id, "role": m.role, "content": m.content, "created_at": m.created_at.isoformat() if m.created_at else None} for m in messages]}


@app.get("/api/modules/status")
def modules_status():
    ai = bool(settings.openai_api_key)
    return {
      "literature_discovery": {"status":"available", "sources":["Crossref","OpenAlex","PubMed","Taylor & Francis","Wiley","SAGE","Oxford University Press","Cambridge University Press","ACS","RSC","IEEE","BMJ","Scopus (authorized Elsevier API)","ScienceDirect (authorized Elsevier API)","Springer Nature / Nature (authorized API)"], "note":"Some publishers are discovered through Crossref DOI metadata; this is not direct full-text access."},
      "paper_screening": {"status":"available" if ai else "needs_api_key"},
      "research_gap_novelty": {"status":"available" if ai else "needs_api_key"},
      "toc_generator": {"status":"available" if ai else "needs_api_key"},
      "manuscript_writer": {"status":"available" if ai else "needs_api_key"},
      "diagram_generator": {"status":"available" if ai else "needs_api_key", "output":"Mermaid source; frontend renders/export image"},
      "reference_manager": {"status":"available", "formats":["PDF","DOCX","TXT"], "styles":["Vancouver","APA","Harvard","IEEE"], "note":"Extraction and AI-assisted formatting require human verification."},
      "trust_report": {"status":"available", "note":"Candidate paragraph-to-source matching against project metadata/abstracts; not definitive claim verification."},
      "plagiarism_similarity": {"status":"available", "scope":"Internal project abstracts only", "ai_detection":"not provided"},
      "secure_auth": {"status":"available", "methods":["signup","login","signed bearer token"], "note":"Set a unique AUTH_SECRET before deployment; migrate existing users to password login."},
      "frontend_integration": {"status":"available", "config_endpoint":"/api/frontend/config", "docs":"/docs", "note":"Frontend must call these endpoints and implement upload/diagram rendering/WebRTC UI."},
      "research_voice_assistant": {"status":"configured" if ai else "needs_api_key", "transport":"WebRTC", "session_endpoint":"/api/voice/session", "note":"Browser WebRTC client still required; provider usage may be billed."}
    }
