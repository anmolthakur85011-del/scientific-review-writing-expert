from pydantic import BaseModel, EmailStr, Field
from typing import Optional

class RegisterIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    email: str = Field(min_length=5, max_length=320)
    institution: str = Field(min_length=1, max_length=240)

class ProjectIn(BaseModel):
    user_id: int
    title: str = Field(min_length=5, max_length=500)

class SearchIn(BaseModel):
    project_id: int
    query: Optional[str] = None
    max_results: int = Field(default=50, ge=1, le=200)

class AIRequest(BaseModel):
    project_id: int
    instruction: Optional[str] = None
    content: Optional[str] = None
