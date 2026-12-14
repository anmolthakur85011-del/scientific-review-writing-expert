import httpx
from .config import settings

async def ask_ai(system_prompt: str, user_prompt: str):
    if not settings.openai_api_key:
        return {"available": False, "message": "AI provider is not configured. Add OPENAI_API_KEY in the deployment environment."}
    url = settings.openai_base_url.rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {settings.openai_api_key}", "Content-Type": "application/json"}
    payload = {"model": settings.openai_model, "temperature": 0.2,
               "messages": [{"role":"system","content":system_prompt},{"role":"user","content":user_prompt}]}
    async with httpx.AsyncClient(timeout=120) as client:
        r = await client.post(url, headers=headers, json=payload)
        r.raise_for_status()
        data = r.json()
    return {"available": True, "text": data["choices"][0]["message"]["content"]}
