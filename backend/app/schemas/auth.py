from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class Credentials(BaseModel):
    email: EmailStr = Field(max_length=254)
    password: str = Field(min_length=8, max_length=128)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    created_at: datetime
    role: Literal["admin", "customer"] = "customer"

    @classmethod
    def from_user(cls, user: Any) -> UserOut:
        return cls(id=user.id, email=user.email, created_at=user.created_at, role=user.role)
