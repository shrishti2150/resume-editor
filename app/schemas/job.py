"""What the AI extracts from a job description (structured-output friendly)."""

from pydantic import BaseModel, Field


class JDAnalysis(BaseModel):
    title: str = Field(description="job title as written, or '' if unclear")
    company: str = Field(description="hiring company as written, or ''")
    seniority: str = Field(description="e.g. 'Senior', 'Lead', 'Entry level', or ''")
    skills: list[str] = Field(description="concrete skills, tools and technologies asked for")
    keywords: list[str] = Field(
        description="other important terms a recruiter or ATS would look for (domains, "
        "methods, certifications, industry words), not already in skills"
    )
    requirements: list[str] = Field(description="must-have requirements, one per item, verbatim")
    nice_to_have: list[str] = Field(description="preferred / bonus qualifications, verbatim")
    responsibilities: list[str] = Field(description="main duties, short phrases")


def analysis_text(a: JDAnalysis) -> str:
    """Compact text of an analysis, for AI context."""
    parts = [
        f"Title: {a.title}" if a.title else "",
        f"Company: {a.company}" if a.company else "",
        f"Seniority: {a.seniority}" if a.seniority else "",
        "Skills: " + ", ".join(a.skills) if a.skills else "",
        "Keywords: " + ", ".join(a.keywords) if a.keywords else "",
        *(f"Requirement: {r}" for r in a.requirements),
        *(f"Nice to have: {n}" for n in a.nice_to_have),
        *(f"Responsibility: {r}" for r in a.responsibilities),
    ]
    return "\n".join(p for p in parts if p)
