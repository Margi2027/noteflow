from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field

class LoginIn(BaseModel):
    username: str
    password: str

class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=80)
    password: str = Field(min_length=8, max_length=128)
    role: str = "user"

class UserUpdate(BaseModel):
    username: str | None = Field(default=None, min_length=3, max_length=80)
    password: str | None = Field(default=None, min_length=8, max_length=128)
    role: str | None = None

class UserOut(BaseModel):
    id: int
    username: str
    role: str
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)

class NoteIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    content: str = Field(default="", max_length=5000)
    category_id: int | None = None

class NoteOut(BaseModel):
    id: int
    title: str
    content: str
    category_id: int | None
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)

class DraftIn(BaseModel):
    id: int | None = None              # set = update this draft
    note_id: int | None = None         # set = draft of an edit to this note
    title: str = Field(min_length=1, max_length=120)
    content: str = Field(default="", max_length=5000)
    category_id: int | None = None

class DraftOut(BaseModel):
    id: int
    note_id: int | None
    title: str
    content: str
    category_id: int | None
    updated_at: datetime
    model_config = ConfigDict(from_attributes=True)

class CategoryIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
