"""Admin-only analytics and hospital review API contracts."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class AdminAnalyticsResponse(BaseModel):
    total_assessments: int = 0
    critical_assessments: int = 0
    critical_percentage: float = 0.0
    top_specialties: list[dict[str, str | int]] = Field(default_factory=list)
    active_governorates: list[dict[str, str | int]] = Field(default_factory=list)


class HospitalReviewUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_active: bool
    review_note: str | None = Field(default=None, max_length=500)


class AdminHospitalItem(BaseModel):
    id: str
    name_ar: str
    name_en: str | None = None
    governorate_ar: str | None = None
    address_ar: str | None = None
    source_url: str | None = None
    is_active: bool = True
    review_note: str | None = None
    updated_at: datetime | None = None


class AdminUserItem(BaseModel):
    id: int
    name: str
    email: str
    role: Literal["patient", "admin"]
    is_active: bool
    created_at: datetime


class AdminUserRoleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["patient", "admin"]
