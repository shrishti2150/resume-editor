import json
import uuid
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import Column, Integer, MetaData, Table, create_engine, insert, select, text

from app.models.types import ResumeDocumentJSON, ResumeSettingsJSON
from app.resume.samples import sample_resume
from app.schemas.resume import (
    CURRENT_SCHEMA_VERSION,
    Bullet,
    ExperienceEntry,
    ExperienceSection,
    ResumeDocument,
    ResumeSettings,
    SkillGroup,
    dump_resume,
    iter_nodes,
    load_resume,
)

SECTION_TYPES = {
    "summary",
    "experience",
    "education",
    "skills",
    "projects",
    "certifications",
    "custom",
}


def test_sample_covers_every_section_type() -> None:
    doc = sample_resume()
    assert {s.type for s in doc.sections} == SECTION_TYPES
    assert doc.contact.name


def test_every_node_has_a_unique_uuid() -> None:
    doc = sample_resume()
    ids = [n.id for n in iter_nodes(doc)]
    assert all(isinstance(i, uuid.UUID) for i in ids)
    assert len(ids) == len(set(ids))
    # Spot-check that bullets and entries are included, not just sections.
    exp = next(s for s in doc.sections if isinstance(s, ExperienceSection))
    assert exp.entries[0].bullets[0].id in ids
    assert exp.entries[0].id in ids


def test_ids_are_stable_across_round_trip() -> None:
    doc = sample_resume()
    stored = json.loads(json.dumps(dump_resume(doc)))
    reloaded = load_resume(stored)
    assert reloaded == doc
    assert [n.id for n in iter_nodes(reloaded)] == [n.id for n in iter_nodes(doc)]
    # Serialisation is deterministic: untouched content stays byte-identical.
    assert json.dumps(dump_resume(reloaded)) == json.dumps(dump_resume(doc))


def test_duplicate_ids_rejected() -> None:
    dup = uuid.uuid4()
    with pytest.raises(ValidationError, match="duplicate id"):
        ResumeDocument(
            sections=[
                ExperienceSection(
                    entries=[ExperienceEntry(bullets=[Bullet(id=dup, text="a")])],
                ),
                ExperienceSection(id=dup),
            ]
        )


def test_unknown_fields_rejected() -> None:
    data = dump_resume(sample_resume())
    data["sections"][0]["surprise"] = "x"
    with pytest.raises(ValidationError, match="Extra inputs"):
        load_resume(data)


def test_unknown_section_type_rejected() -> None:
    data = dump_resume(sample_resume())
    data["sections"][0]["type"] = "hobbies"
    with pytest.raises(ValidationError):
        load_resume(data)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"start_date": "2020-13"}, "String should match pattern"),
        ({"start_date": "March 2020"}, "String should match pattern"),
        ({"start_date": "2021", "end_date": "2020"}, "end_date is before start_date"),
        ({"current": True, "end_date": "2022"}, "cannot have an end_date"),
    ],
)
def test_date_validation(kwargs: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        ExperienceEntry(**kwargs)


def test_text_is_stripped_and_kept_verbatim() -> None:
    bullet = Bullet(text="  Reduced p99 latency to <5ms & saved **$2M**  ")
    assert bullet.text == "Reduced p99 latency to <5ms & saved **$2M**"


def test_blank_bullets_and_skills_rejected() -> None:
    with pytest.raises(ValidationError):
        Bullet(text="   ")
    with pytest.raises(ValidationError, match="skills cannot be blank"):
        SkillGroup(skills=["SQL", "  "])


def test_invalid_contact_fields_rejected() -> None:
    data = dump_resume(sample_resume())
    data["contact"]["email"] = "not-an-email"
    with pytest.raises(ValidationError):
        load_resume(data)
    data = dump_resume(sample_resume())
    data["contact"]["links"][0]["url"] = "javascript:alert(1)"
    with pytest.raises(ValidationError):
        load_resume(data)


def test_empty_document_is_valid() -> None:
    doc = ResumeDocument()
    assert doc.schema_version == CURRENT_SCHEMA_VERSION
    assert doc.sections == []


def test_find_by_id() -> None:
    doc = sample_resume()
    exp = next(s for s in doc.sections if isinstance(s, ExperienceSection))
    bullet = exp.entries[0].bullets[1]
    assert doc.find(bullet.id) is bullet
    assert doc.find(uuid.uuid4()) is None


# --- versioning -------------------------------------------------------------------


def test_missing_version_treated_as_current() -> None:
    data = dump_resume(sample_resume())
    del data["schema_version"]
    assert load_resume(data).schema_version == CURRENT_SCHEMA_VERSION


@pytest.mark.parametrize("version", [0, CURRENT_SCHEMA_VERSION + 1, "1"])
def test_unsupported_versions_rejected(version: object) -> None:
    data = dump_resume(sample_resume())
    data["schema_version"] = version
    with pytest.raises(ValueError, match="unsupported resume schema_version"):
        load_resume(data)


def test_json_schema_is_exportable() -> None:
    schema = ResumeDocument.model_json_schema()
    assert schema["additionalProperties"] is False
    assert "sections" in schema["properties"]


# --- settings -----------------------------------------------------------------------


def test_settings_order_and_visibility() -> None:
    doc = sample_resume()
    skills, summary = doc.sections[3], doc.sections[0]
    exp = doc.sections[1]
    assert isinstance(exp, ExperienceSection)
    settings = ResumeSettings(
        section_order=[skills.id, summary.id],
        hidden_ids={exp.entries[1].id},
        locked_section_ids={summary.id},
        page_limit=1,
    )
    settings.check_against(doc)
    ordered = settings.ordered_sections(doc)
    assert [s.id for s in ordered[:2]] == [skills.id, summary.id]
    assert len(ordered) == len(doc.sections)
    # Hiding never removes content.
    assert exp.entries[1] in exp.entries


def test_settings_reject_unknown_ids() -> None:
    doc = sample_resume()
    bullet_id = doc.sections[1].entries[0].bullets[0].id  # type: ignore[union-attr]
    with pytest.raises(ValueError, match="unknown ids"):
        ResumeSettings(hidden_ids={bullet_id}).check_against(doc)
    with pytest.raises(ValueError, match="unknown ids"):
        ResumeSettings(locked_section_ids={uuid.uuid4()}).check_against(doc)
    with pytest.raises(ValueError, match="duplicates"):
        sid = doc.sections[0].id
        ResumeSettings(section_order=[sid, sid]).check_against(doc)


@pytest.mark.parametrize("limit", [0, 11])
def test_page_limit_bounds(limit: int) -> None:
    with pytest.raises(ValidationError):
        ResumeSettings(page_limit=limit)


# --- DB column types -----------------------------------------------------------------


def test_json_columns_validate_on_write_and_read() -> None:
    engine = create_engine("sqlite:///:memory:")
    metadata = MetaData()
    table = Table(
        "probe",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("doc", ResumeDocumentJSON()),
        Column("settings", ResumeSettingsJSON()),
    )
    metadata.create_all(engine)
    doc = sample_resume()

    with engine.begin() as conn:
        conn.execute(insert(table).values(id=1, doc=doc, settings=ResumeSettings(page_limit=2)))
        row = conn.execute(select(table.c.doc, table.c.settings)).one()
    assert row.doc == doc
    assert row.settings.page_limit == 2

    with engine.begin() as conn, pytest.raises(Exception, match="Extra inputs"):
        conn.execute(insert(table).values(id=2, doc={"sections": [], "bogus": 1}))

    # Corrupt data already on disk is caught on read, not silently returned.
    with engine.begin() as conn:
        conn.execute(text("""INSERT INTO probe (id, doc) VALUES (3, '{"schema_version": 99}')"""))
        with pytest.raises(ValueError, match="unsupported"):
            conn.execute(select(table.c.doc).where(table.c.id == 3)).one()
