"""Request authentication, resource ownership checks and basic abuse controls."""
import time
from collections import defaultdict, deque
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse
from .advanced import _decode_token
from .database import SessionLocal
from .models import User, Project, Paper, UploadedDocument, VoiceConversation
from .config import settings
PUBLIC = {"/", "/api/health", "/api/auth/signup", "/api/auth/login", "/api/auth/register", "/api/modules/status", "/api/modules/catalog", "/api/frontend/config"}
WINDOW, LIMIT = 60, max(10, settings.rate_limit_per_minute)
_hits = defaultdict(deque)
class SecurityMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        path = request.url.path
        ip = request.client.host if request.client else "unknown"
        now = time.time(); q = _hits[ip]
        while q and now-q[0] > WINDOW: q.popleft()
        if len(q) >= LIMIT:
            return JSONResponse({"detail":"Rate limit exceeded. Retry shortly."}, status_code=429, headers={"Retry-After":"60"})
        q.append(now)
        if request.method != "OPTIONS" and path.startswith("/api/") and path not in PUBLIC and not path.startswith(("/api/docs", "/api/openapi.json", "/api/redoc")):
            auth = request.headers.get("authorization", "")
            if not auth.lower().startswith("bearer "):
                return JSONResponse({"detail":"Bearer token required"}, status_code=401)
            try: uid = _decode_token(auth.split(" ",1)[1])
            except Exception: return JSONResponse({"detail":"Invalid or expired access token"}, status_code=401)
            db = SessionLocal()
            try:
                if not db.get(User, uid): return JSONResponse({"detail":"User no longer exists"}, status_code=401)
                parts = path.strip("/").split("/"); project_id = None
                if len(parts) >= 3 and parts[1] == "projects" and parts[2].isdigit(): project_id = int(parts[2])
                elif len(parts) >= 3 and parts[1] == "documents" and parts[2].isdigit():
                    doc = db.get(UploadedDocument, int(parts[2])); project_id = doc.project_id if doc else -1
                elif len(parts) >= 3 and parts[1] in {"trust-report"} and parts[2].isdigit(): project_id = int(parts[2])
                elif len(parts) >= 4 and parts[1] == "plagiarism" and parts[3].isdigit(): project_id = int(parts[3])
                elif len(parts) >= 4 and parts[1] == "screening" and parts[2] == "decision" and parts[3].isdigit():
                    paper = db.get(Paper, int(parts[3])); project_id = paper.project_id if paper else -1
                elif len(parts) >= 4 and parts[1] == "voice" and parts[2] == "conversations" and parts[3].isdigit():
                    conv = db.get(VoiceConversation, int(parts[3]))
                    if not conv or conv.user_id != uid: return JSONResponse({"detail":"Conversation not found"}, status_code=404)
                if project_id is not None:
                    project = db.get(Project, project_id)
                    if not project or project.user_id != uid: return JSONResponse({"detail":"Project not found"}, status_code=404)
                request.state.user_id = uid
            finally: db.close()
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), geolocation=(), microphone=(self)")
        if path.startswith("/api/"): response.headers.setdefault("Cache-Control", "no-store")
        return response
