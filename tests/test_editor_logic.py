"""Pure editing logic, rich text and rendering (no HTTP)."""

import json
import uuid

import pytest

from app.resume import edit
from app.resume.render import render_resume
from app.resume.repo import prune_settings
from app.resume.richtext import render_inline, to_plain
from app.resume.samples import sample_resume
from app.schemas.resume import (
    ExperienceSection,
    ResumeDocument,
    ResumeSettings,
    SkillsSection,
    SummarySection,
    dump_resume,
)

# --- rich text ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "html"),
    [
        ("plain", "plain"),
        ("**bold** and *italic*", "<strong>bold</strong> and <em>italic</em>"),
        ("a **b *c* d** e", "a <strong>b <em>c</em> d</strong> e"),
        (
            "[site](https://example.com)",
            '<a href="https://example.com" rel="noopener noreferrer">site</a>',
        ),
        ("2 * 3 * 4", "2 * 3 * 4"),  # spaced asterisks aren't emphasis
        ("**unclosed", "**unclosed"),
    ],
)
def test_render_inline(text: str, html: str) -> None:
    assert str(render_inline(text)) == html


@pytest.mark.parametrize(
    "evil",
    [
        "<script>alert(1)</script>",
        '<img src=x onerror="alert(1)">',
        "[x](javascript:alert(1))",
        '[x](https://e.com" onmouseover="alert(1))',
        "**<b>nested</b>**",
    ],
)
def test_render_inline_never_emits_user_html(evil: str) -> None:
    html = str(render_inline(evil))
    for tag in ("<script", "<img", "<b>"):
        assert tag not in html
    assert 'href="javascript' not in html
    assert 'onmouseover="' not in html  # quotes stay escaped, so no attribute injection
    assert 'onerror="' not in html


def test_to_plain() -> None:
    assert to_plain("**Led** *8* via [site](https://e.com)") == "Led 8 via site"


# --- editing operations ---------------------------------------------------------------


def _ids(doc: ResumeDocument) -> list[uuid.UUID]:
    return [s.id for s in doc.sections]


def test_add_section_of_each_type() -> None:
    doc = ResumeDocument()
    for section_type in edit.SECTION_CLASSES:
        doc, new_id = edit.add_section(doc, section_type)
        assert doc.sections[-1].id == new_id
        assert doc.sections[-1].type == section_type
    assert len(doc.sections) == 7
    with pytest.raises(edit.EditError):
        edit.add_section(doc, "hobbies")


def test_edits_never_mutate_the_input() -> None:
    doc = sample_resume()
    before = json.dumps(dump_resume(doc))
    edit.add_section(doc, "summary")
    edit.delete(doc, doc.sections[0].id)
    edit.move(doc, doc.sections[0].id, 1)
    edit.update_fields(doc, doc.contact.id, {"name": "Changed"})
    assert json.dumps(dump_resume(doc)) == before


def test_add_children() -> None:
    doc = sample_resume()
    exp = doc.sections[1]
    assert isinstance(exp, ExperienceSection)

    doc2, entry_id = edit.add_child(doc, exp.id)
    assert doc2.sections[1].entries[-1].id == entry_id  # type: ignore[union-attr]
    doc3, bullet_id = edit.add_child(doc2, entry_id)
    assert doc3.find(bullet_id) is not None
    doc4, link_id = edit.add_child(doc3, doc3.contact.id)
    assert doc4.contact.links[-1].id == link_id
    # A summary section has no entries; a skill group has no bullets.
    with pytest.raises(edit.EditError):
        edit.add_child(doc, doc.sections[0].id)
    skills = doc.sections[3]
    assert isinstance(skills, SkillsSection)
    with pytest.raises(edit.EditError):
        edit.add_child(doc, skills.entries[0].id)


def test_update_fields_only_touches_whitelisted_fields() -> None:
    doc = sample_resume()
    exp = doc.sections[1]
    assert isinstance(exp, ExperienceSection)
    entry = exp.entries[1]
    new_doc = edit.update_fields(
        doc,
        entry.id,
        {
            "title": "Staff PM",
            "start_date": "2019-07",
            "end_date": "",
            # `current` unchecked => absent => False; id/bullets can't be set from a form.
            "id": str(uuid.uuid4()),
            "bullets": "[]",
        },
    )
    updated = new_doc.find(entry.id)
    assert updated is not None
    assert updated.title == "Staff PM"  # type: ignore[attr-defined]
    assert updated.end_date is None  # type: ignore[attr-defined]
    assert updated.current is False  # type: ignore[attr-defined]
    assert len(updated.bullets) == 1  # type: ignore[attr-defined]


def test_update_preserves_untouched_sections_exactly() -> None:
    doc = sample_resume()
    new_doc = edit.update_fields(doc, doc.contact.id, {"name": "Someone Else"})
    before = dump_resume(doc)["sections"]
    after = dump_resume(new_doc)["sections"]
    assert json.dumps(before) == json.dumps(after)


def test_update_rejects_invalid_values() -> None:
    doc = sample_resume()
    exp = doc.sections[1]
    assert isinstance(exp, ExperienceSection)
    with pytest.raises(edit.InvalidField, match="Start: use YYYY or YYYY-MM"):
        edit.update_fields(doc, exp.entries[0].id, {"start_date": "March"})
    with pytest.raises(edit.InvalidField, match="Section title: can't be empty"):
        edit.update_fields(doc, exp.id, {"title": "   "})


def test_skills_parse_from_comma_list() -> None:
    doc = sample_resume()
    skills = doc.sections[3]
    assert isinstance(skills, SkillsSection)
    group = skills.entries[0]
    new_doc = edit.update_fields(
        doc, group.id, {"category": "Tools", "skills": "Jira, , Figma ,SQL"}
    )
    assert new_doc.find(group.id).skills == ["Jira", "Figma", "SQL"]  # type: ignore[union-attr]


def test_move_and_bounds() -> None:
    doc = sample_resume()
    order = _ids(doc)
    moved = edit.move(doc, order[0], 1)
    assert _ids(moved) == [order[1], order[0], *order[2:]]
    assert _ids(edit.move(doc, order[0], -1)) == order  # already first
    assert _ids(edit.move(doc, order[-1], 1)) == order  # already last
    with pytest.raises(edit.EditError):
        edit.move(doc, doc.contact.id, 1)
    with pytest.raises(edit.EditError):
        edit.move(doc, order[0], 2)


def test_move_bullet_within_entry() -> None:
    doc = sample_resume()
    exp = doc.sections[1]
    assert isinstance(exp, ExperienceSection)
    b0, b1 = exp.entries[0].bullets
    moved = edit.move(doc, b1.id, -1)
    assert [b.id for b in moved.sections[1].entries[0].bullets] == [b1.id, b0.id]  # type: ignore[union-attr]


def test_delete() -> None:
    doc = sample_resume()
    gone = doc.sections[2].id
    new_doc = edit.delete(doc, gone)
    assert gone not in _ids(new_doc)
    assert len(new_doc.sections) == len(doc.sections) - 1
    with pytest.raises(edit.EditError):
        edit.delete(doc, doc.contact.id)
    with pytest.raises(edit.NodeNotFound):
        edit.delete(doc, uuid.uuid4())


def test_prune_settings_after_delete() -> None:
    doc = sample_resume()
    a, b = doc.sections[0].id, doc.sections[1].id
    settings = ResumeSettings(section_order=[b, a], hidden_ids={a}, locked_section_ids={a, b})
    pruned = prune_settings(settings, edit.delete(doc, a))
    assert pruned.section_order == [b]
    assert pruned.hidden_ids == set()
    assert pruned.locked_section_ids == {b}


# --- rendering ------------------------------------------------------------------------


def test_render_contains_content_and_formatting() -> None:
    doc = sample_resume()
    html = str(render_resume(doc, ResumeSettings()))
    assert "Jordan Rivera" in html
    assert "<strong>6 years</strong>" in html
    assert "Mar 2022 – Present" in html
    assert "Northwind Analytics" in html
    for section in doc.sections:
        assert section.title in html


def test_render_respects_hidden_and_order() -> None:
    doc = sample_resume()
    exp = doc.sections[1]
    assert isinstance(exp, ExperienceSection)
    summary = doc.sections[0]
    assert isinstance(summary, SummarySection)
    settings = ResumeSettings(
        section_order=[exp.id, summary.id], hidden_ids={exp.entries[1].id, doc.sections[2].id}
    )
    html = str(render_resume(doc, settings))
    assert html.index("Experience") < html.index("Summary")
    assert "Contoso Data" not in html  # hidden entry
    assert "University of Texas" not in html  # hidden section
    assert "Northwind" in html


def test_render_escapes_user_content() -> None:
    doc = ResumeDocument()
    doc = edit.update_fields(doc, doc.contact.id, {"name": "<script>x</script>"})
    html = str(render_resume(doc, ResumeSettings()))
    assert "<script>x" not in html
    assert "&lt;script&gt;" in html


def test_render_empty_document() -> None:
    assert "resume-classic" in str(render_resume(ResumeDocument(), ResumeSettings()))
