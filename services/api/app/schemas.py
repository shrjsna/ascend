"""Pydantic v2 request/response contracts for Ascend Connect API."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class RegisterRequest(BaseModel):
    email: str = Field(min_length=3, max_length=120)
    password: str = Field(min_length=4, max_length=128)
    username: str = Field(min_length=2, max_length=60)
    handle: str | None = Field(default=None, min_length=3, max_length=32)
    college: str = ""
    skills: dict[str, float] = Field(default_factory=lambda: {"python": 0.7})
    target_skills: dict[str, float] = Field(default_factory=dict)
    goals: dict[str, float] = Field(default_factory=lambda: {"win": 0.6, "learn": 0.4})
    level: int = Field(default=1, ge=0, le=4)


class LoginRequest(BaseModel):
    email: str
    password: str


class ProfileUpdate(BaseModel):
    username: str = Field(min_length=2, max_length=60)
    college: str = ""
    skills: dict[str, float] = Field(default_factory=dict)
    target_skills: dict[str, float] = Field(default_factory=dict)
    goals: dict[str, float] = Field(default_factory=lambda: {"win": 0.6, "learn": 0.4})
    level: int = Field(default=1, ge=0, le=4)


class LocationUpdate(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class ConsentUpdate(BaseModel):
    purpose: Literal["location", "discoverable", "ai_resume", "email_notifications"]
    granted: bool
    notice_version: str = "2026-12-v1"


class EventCreate(BaseModel):
    title: str = Field(min_length=3, max_length=180)
    description: str = ""
    kind: Literal["hackathon", "meetup", "workshop"] = "hackathon"
    starts_at: datetime
    ends_at: datetime
    lat: float | None = None
    lng: float | None = None
    venue_name: str = ""
    city: str = ""
    is_online: bool = False
    url: str = ""
    max_team_size: int = Field(default=4, ge=1, le=10)


class EventIngestPayload(BaseModel):
    format: Literal["jsonld", "ical"]
    source: str = "external"
    content: str


class RsvpRequest(BaseModel):
    visibility: Literal["attendees", "hidden"] = "attendees"
    looking_for_team: bool = True


class RoleSpecIn(BaseModel):
    name: str
    skills: dict[str, float]
    count: int = Field(default=1, ge=1, le=6)
    must: list[str] = Field(default_factory=list)


class TeamCreate(BaseModel):
    event_id: str
    name: str = Field(min_length=2, max_length=80)
    capacity: int = Field(default=4, ge=2, le=10)
    roles: list[RoleSpecIn]
    goals: dict[str, float] = Field(default_factory=lambda: {"win": 0.6, "learn": 0.4})
    commitment_hours: float = 12.0
    mode: Literal["offline", "online", "any"] = "any"
    min_overlap_hours: int = 0


class JoinRequestCreate(BaseModel):
    message: str = Field(default="", max_length=500)


class DmRequestCreate(BaseModel):
    target_user_id: str
    intro: str = Field(min_length=1, max_length=500)


class DmRespondRequest(BaseModel):
    accept: bool


class MessageCreate(BaseModel):
    conversation_id: str
    body: str = Field(min_length=1, max_length=4000)
    client_id: str


class ReportCreate(BaseModel):
    target_user_id: str
    reason: Literal["spam", "harassment", "fake", "inappropriate", "other"]
    details: str = ""
    message_id: int | None = None


class JdMatchRequest(BaseModel):
    jd_text: str = Field(min_length=10)
    resume_text: str | None = None
    skills: dict[str, float] | None = None
    max_gaps: int = Field(default=8, ge=1, le=20)


class WorkMarkerCreate(BaseModel):
    event_id: str
    event_kind: Literal["hackathon", "meetup", "workshop"] = "hackathon"
    team_id: str
    members: list[str]
    skills_used: dict[str, list[str]] = Field(default_factory=dict)
    ratings: dict[str, int] = Field(default_factory=dict)  # "rater:ratee" -> 1..5
    completed: bool = True


class FeedbackOutcomeIn(BaseModel):
    session_id: str
    kind: Literal["event", "team"]
    item_id: str
    outcome: Literal[
        "dismissed", "declined", "shown", "clicked", "bookmarked",
        "requested", "rsvped", "accepted", "attended", "completed", "rated_high",
    ]
