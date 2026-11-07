"""Structured LinkedIn profile data, parsed from what the user provides.

Shaped for structured outputs (every field present; empty string / list when absent).
"""

import re

from pydantic import BaseModel, Field

LINKEDIN_URL = re.compile(r"^https://([a-z]{2,3}\.)?(www\.)?linkedin\.com/in/[A-Za-z0-9\-_%]+/?$")


class LinkedInPosition(BaseModel):
    title: str
    company: str
    location: str
    start_date: str = Field(description="YYYY-MM or YYYY as written; empty if unknown")
    end_date: str = Field(description="YYYY-MM or YYYY; empty if current")
    current: bool
    description: str = Field(description="the role description, verbatim")


class LinkedInEducation(BaseModel):
    school: str
    degree: str
    field_of_study: str
    start_date: str
    end_date: str


class LinkedInCertification(BaseModel):
    name: str
    issuer: str
    date: str


class LinkedInProfileData(BaseModel):
    name: str
    headline: str
    location: str
    about: str = Field(description="the About / Summary section, verbatim")
    positions: list[LinkedInPosition]
    education: list[LinkedInEducation]
    skills: list[str]
    certifications: list[LinkedInCertification]
    languages: list[str]
    other: list[str] = Field(
        description="anything else (honours, publications, volunteering…), verbatim lines"
    )


def profile_text(data: LinkedInProfileData) -> str:
    """Compact plain text of a profile, for AI context."""
    lines: list[str] = []
    head = " · ".join(v for v in (data.name, data.headline, data.location) if v)
    if head:
        lines.append(head)
    if data.about:
        lines.append(f"About: {data.about}")
    for p in data.positions:
        when = f"{p.start_date or '?'} – {'present' if p.current else (p.end_date or '?')}"
        lines.append(
            f"Role: {p.title} at {p.company}"
            + (f", {p.location}" if p.location else "")
            + f" ({when})"
        )
        if p.description:
            lines.append(f"  {p.description}")
    for e in data.education:
        lines.append(
            f"Education: {', '.join(v for v in (e.degree, e.field_of_study, e.school) if v)}"
            + (f" ({e.start_date}–{e.end_date})" if e.start_date or e.end_date else "")
        )
    if data.skills:
        lines.append("Skills: " + ", ".join(data.skills))
    for c in data.certifications:
        lines.append(
            f"Certification: {c.name}" + (f" ({c.issuer}, {c.date})" if c.issuer or c.date else "")
        )
    if data.languages:
        lines.append("Languages: " + ", ".join(data.languages))
    lines.extend(f"Other: {o}" for o in data.other)
    return "\n".join(lines)
