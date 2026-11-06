"""Sample resume for tests and the seed script. Fictional person."""

from app.schemas.resume import (
    Bullet,
    CertificationEntry,
    CertificationsSection,
    Contact,
    ContactLink,
    CustomEntry,
    CustomSection,
    EducationEntry,
    EducationSection,
    ExperienceEntry,
    ExperienceSection,
    ProjectEntry,
    ProjectsSection,
    ResumeDocument,
    SkillGroup,
    SkillsSection,
    SummarySection,
)


def sample_resume() -> ResumeDocument:
    """A complete resume touching every section type. Fresh IDs on each call."""
    return ResumeDocument(
        contact=Contact(
            name="Jordan Rivera",
            headline="Product Manager",
            email="jordan.rivera@example.com",
            phone="+1 555 010 0199",
            location="Austin, TX",
            links=[ContactLink(label="LinkedIn", url="https://www.linkedin.com/in/example")],
        ),
        sections=[
            SummarySection(
                content="Product manager with **6 years** shipping B2B analytics tools."
            ),
            ExperienceSection(
                entries=[
                    ExperienceEntry(
                        title="Senior Product Manager",
                        organization="Northwind Analytics",
                        location="Remote",
                        start_date="2022-03",
                        current=True,
                        bullets=[
                            Bullet(text="Led a team of 8 to launch self-serve dashboards."),
                            Bullet(text="Cut onboarding time by *40%* with guided setup."),
                        ],
                    ),
                    ExperienceEntry(
                        title="Product Manager",
                        organization="Contoso Data",
                        start_date="2019-06",
                        end_date="2022-02",
                        bullets=[Bullet(text="Owned the reporting API used by 300+ customers.")],
                    ),
                ]
            ),
            EducationSection(
                entries=[
                    EducationEntry(
                        institution="University of Texas at Austin",
                        degree="B.S.",
                        field_of_study="Information Science",
                        start_date="2015",
                        end_date="2019",
                    )
                ]
            ),
            SkillsSection(
                entries=[
                    SkillGroup(category="Product", skills=["Roadmapping", "User research"]),
                    SkillGroup(category="Technical", skills=["SQL", "Python"]),
                ]
            ),
            ProjectsSection(
                entries=[
                    ProjectEntry(
                        name="Open-source survey kit",
                        url="https://example.com/survey-kit",
                        start_date="2021",
                        bullets=[Bullet(text="Used by 50+ research teams.")],
                    )
                ]
            ),
            CertificationsSection(
                entries=[
                    CertificationEntry(
                        name="Certified Scrum Product Owner",
                        issuer="Scrum Alliance",
                        issued="2020-05",
                    )
                ]
            ),
            CustomSection(
                title="Volunteering",
                entries=[
                    CustomEntry(
                        heading="Mentor",
                        subheading="Code Austin",
                        start_date="2020",
                        current=True,
                    )
                ],
            ),
        ],
    )
