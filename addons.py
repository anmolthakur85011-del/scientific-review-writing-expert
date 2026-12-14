"""Additional integrated workflows: OA full text, OCR hook, persistent AI jobs."""
import json, re
from io import BytesIO
from urllib.parse import quote
import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, BackgroundTasks
from sqlalchemy.orm import Session
from sqlalchemy import select
from .database import get_db, SessionLocal
from .models import Project, Paper, UploadedDocument, ResearchJob
from .ai import ask_ai

router = APIRouter(prefix="/api", tags=["Integrated advanced workflows"])

async def _run_job(job_id: int):
    db = SessionLocal()
    try:
        job = db.get(ResearchJob, job_id)
        if not job: return
        job.status = "processing"; db.commit()
        payload = json.loads(job.input_json or "{}")
        project = db.get(Project, job.project_id)
        papers = db.scalars(select(Paper).where(Paper.project_id == job.project_id).limit(150)).all()
        evidence = "\n\n".join(f"TITLE: {p.title}\nDOI: {p.doi}\nJOURNAL: {p.journal}\nYEAR: {p.year}\nABSTRACT: {p.abstract}" for p in papers)
        kind = job.job_type
        if kind == "gap_analysis":
            system = "Critically synthesize pharmaceutical literature. Separate supported findings, contradictions, limitations, evidence gaps and hypotheses. Never invent citations or novelty claims."
            prompt = f"Review title: {project.title}\nCollected evidence:\n{evidence}\nUser instructions: {payload.get('instruction','Identify evidence-supported gaps and novelty hypotheses.')}"
        elif kind == "toc":
            system = "Design a rigorous hierarchical pharmaceutical review outline. Avoid generic/repetitive headings; include critical comparison, translational relevance and limitations where supported."
            prompt = f"Title: {project.title}\nEvidence inventory:\n{evidence}\nInstructions: {payload.get('instruction','Create a detailed Q1-style review outline.')}"
        elif kind == "manuscript":
            system = "Write a critical scientific review using only supplied evidence. Do not fabricate study results, citations, DOI, numbers or mechanisms. Flag missing evidence and contradictory findings."
            prompt = f"Title: {project.title}\nApproved outline: {payload.get('outline','Not supplied')}\nEvidence:\n{evidence}\nAdditional instructions: {payload.get('instruction','Draft a critical review.')}"
        else:
            system = "Draft one scientific review section from supplied source evidence only. Never invent facts or citations; flag evidence limitations."
            prompt = f"Section: {payload.get('section','')}\nTopic: {project.title}\nEvidence:\n{evidence}\nInstructions: {payload.get('instruction','')}"
        result = await ask_ai(system, prompt[:90000])
        job.result_text = str(result.get("text", "")) if result.get("available") else json.dumps(result)
        job.status = "completed" if result.get("available") else "needs_configuration"
        db.commit()
    except Exception as exc:
        try:
            job = db.get(ResearchJob, job_id)
            if job: job.status="failed"; job.error_text=str(exc)[:2000]; db.commit()
        except Exception: pass
    finally: db.close()

@router.post("/projects/{project_id}/jobs")
def create_job(project_id: int, payload: dict, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)):
    uid = getattr(request.state, "user_id", None)
    project = db.get(Project, project_id)
    if not project or project.user_id != uid: raise HTTPException(404, "Project not found")
    kind = str(payload.get("type", ""))
    if kind not in {"gap_analysis", "toc", "manuscript", "section"}: raise HTTPException(400, "Supported job types: gap_analysis, toc, manuscript, section")
    job = ResearchJob(project_id=project_id, user_id=uid, job_type=kind, input_json=json.dumps(payload, ensure_ascii=False))
    db.add(job); db.commit(); db.refresh(job)
    background.add_task(_run_job, job.id)
    return {"job_id": job.id, "status": job.status, "type": kind, "poll_url": f"/api/jobs/{job.id}"}

@router.get("/jobs/{job_id}")
def get_job(job_id: int, request: Request, db: Session = Depends(get_db)):
    job = db.get(ResearchJob, job_id)
    if not job or job.user_id != getattr(request.state, "user_id", None): raise HTTPException(404, "Job not found")
    return {"job_id":job.id,"project_id":job.project_id,"type":job.job_type,"status":job.status,"result":job.result_text or None,"error":job.error_text or None}

@router.post("/papers/fulltext/{paper_id}")
async def retrieve_open_fulltext(paper_id: int, request: Request, db: Session = Depends(get_db)):
    paper = db.get(Paper, paper_id)
    if not paper: raise HTTPException(404, "Paper not found")
    project = db.get(Project, paper.project_id)
    if not project or project.user_id != getattr(request.state, "user_id", None): raise HTTPException(404, "Paper not found")
    if not paper.doi: raise HTTPException(400, "Paper has no DOI")
    # Europe PMC exposes full text only for records with a legally available PMC full-text copy.
    async with httpx.AsyncClient(timeout=25, follow_redirects=True, headers={"User-Agent":"HumanizedReviewWritingExpert/1.0"}) as client:
        search = await client.get("https://www.ebi.ac.uk/europepmc/webservices/rest/search", params={"query":f'DOI:"{paper.doi}" AND OPEN_ACCESS:Y',"format":"json","resultType":"core"})
        if search.status_code != 200: raise HTTPException(502, "Europe PMC lookup unavailable")
        items = search.json().get("resultList",{}).get("result",[])
        pmc = next((x.get("pmcid") for x in items if x.get("pmcid")), None)
        if not pmc: return {"paper_id":paper.id,"status":"not_available_in_europe_pmc","note":"No matching Europe PMC open-access full text found. Try the publisher/institutional access route; no paywall bypass is attempted."}
        xml = await client.get(f"https://www.ebi.ac.uk/europepmc/webservices/rest/{quote(pmc)}/fullTextXML")
        if xml.status_code != 200: raise HTTPException(502, "Open full-text XML could not be retrieved")
    from xml.etree import ElementTree as ET
    try:
        root = ET.fromstring(xml.text)
        extracted = "\n".join(" ".join(t.strip() for t in el.itertext() if t.strip()) for el in root.iter() if el.tag.split("}")[-1] in {"title","p","abstract"})
    except Exception: extracted = re.sub(r"<[^>]+>", " ", xml.text)
    extracted = re.sub(r"\s+", " ", extracted).strip()
    if len(extracted) < 500: raise HTTPException(422, "Full-text XML was returned but could not be reliably extracted")
    doc = UploadedDocument(project_id=paper.project_id, filename=f"{pmc}_open_access_fulltext.xml", file_type="xml", extracted_text=extracted[:2_000_000])
    db.add(doc); db.commit(); db.refresh(doc)
    return {"paper_id":paper.id,"document_id":doc.id,"pmcid":pmc,"status":"open_access_fulltext_saved","characters_extracted":len(extracted),"source":"Europe PMC","note":"Check tables, figures, supplementary files and publisher version before citing."}

@router.post("/documents/ocr/{document_id}")
def ocr_document(document_id: int, request: Request, db: Session = Depends(get_db)):
    doc = db.get(UploadedDocument, document_id)
    if not doc: raise HTTPException(404, "Document not found")
    project = db.get(Project, doc.project_id)
    if not project or project.user_id != getattr(request.state, "user_id", None): raise HTTPException(404, "Document not found")
    return {"document_id":document_id,"status":"ocr_requires_original_file_and_optional_ocr_worker","message":"The current upload pipeline stores extracted text, not original PDF bytes. Enable the optional OCR worker with Tesseract + pdf2image and retain the source file in object storage to OCR scanned pages. This endpoint deliberately does not pretend OCR was performed."}
