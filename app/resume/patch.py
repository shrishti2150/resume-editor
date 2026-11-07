"""AI edit proposals: section-level patches keyed by stable IDs (CLAUDE.md AI rules 2-6).

The AI never rewrites the resume. It proposes patches:

* ``replace`` - set editable fields of an existing node (``target_id``)
* ``insert``  - add a child under ``target_id``: a bullet under an entry, an entry
  under a section, or a link under the contact
* ``delete``  - remove ``target_id``

Every patch is validated against the current document with the same field whitelist
and schema as the editor, and rejected if it touches a locked section. Applying a
patch returns an undo record; undo refuses if the user has changed the text since.
"""

import difflib
import uuid
from typing import Any, Literal

from markupsafe import Markup, escape
from pydantic import BaseModel, Field, ValidationError

from app.resume import edit
from app.resume.fields import display_value, specs_for
from app.schemas.resume import ResumeDocument, ResumeSettings

FieldValue = str | bool | list[str]


class EditPatch(BaseModel):
    op: Literal["replace", "insert", "delete"]
    target_id: uuid.UUID
    fields: dict[str, FieldValue] = Field(default_factory=dict)
    bullets: list[str] = Field(default_factory=list)  # insert entry: its bullet texts
    reason: str = ""
    # Provenance (RE-37): set when the content comes from the user's career vault.
    # The server verifies the ID belongs to the user and fills in the title itself.
    vault_item_id: uuid.UUID | None = None
    vault_item_title: str = ""


class EditProposal(BaseModel):
    plan: list[str] = Field(default_factory=list)
    patches: list[EditPatch] = Field(default_factory=list)


class PatchError(ValueError):
    """The patch can't be applied; the message is user-readable."""


# Tool definition for the model. Not strict: `fields` is an open object whose valid
# keys depend on the target's type; it is validated server-side below instead.
PROPOSE_EDITS_TOOL: dict[str, Any] = {
    "name": "propose_edits",
    "description": (
        "Propose concrete edits to the user's resume. The user reviews each edit and "
        "applies or rejects it; nothing changes until they do. Use exact IDs from "
        "<resume_json>. Only change what needs changing."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "plan": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Short list of what you will change and why.",
            },
            "patches": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "op": {"type": "string", "enum": ["replace", "insert", "delete"]},
                        "target_id": {
                            "type": "string",
                            "description": "replace/delete: the node to change. "
                            "insert: the parent (entry for a bullet, section for an "
                            "entry, contact for a link).",
                        },
                        "fields": {
                            "type": "object",
                            "description": "replace/insert: field name -> new value, "
                            "using the field names shown in <resume_json> (e.g. "
                            '{"text": "..."} for a bullet).',
                        },
                        "bullets": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "insert of an entry only: its bullet texts.",
                        },
                        "reason": {"type": "string", "description": "Why, in one sentence."},
                        "vault_item_id": {
                            "type": "string",
                            "description": "If this edit uses a fact from <vault>, the id from "
                            "its [vault:<id>] line. Omit otherwise.",
                        },
                    },
                    "required": ["op", "target_id", "reason"],
                },
            },
        },
        "required": ["plan", "patches"],
    },
}


# --- helpers ----------------------------------------------------------------------------


def _node(doc: ResumeDocument, node_id: uuid.UUID) -> BaseModel:
    node = doc.find(node_id)
    if node is None:
        raise PatchError("It refers to something that's no longer in the resume.")
    return node


def _form(node: BaseModel, values: dict[str, FieldValue]) -> dict[str, str]:
    """Patch field values -> editor form values (the editor's whitelist applies)."""
    allowed = {s.name: s for s in specs_for(node)}
    unknown = set(values) - set(allowed)
    if unknown:
        raise PatchError(
            f"It tries to set fields that can't be edited: {', '.join(sorted(unknown))}."
        )
    form: dict[str, str] = {}
    # Start from current values so unspecified fields stay as they are.
    for name, spec in allowed.items():
        current = display_value(node, spec)
        if spec.kind == "checkbox":
            if current:
                form[name] = "on"
        else:
            form[name] = current
    for name, value in values.items():
        spec = allowed[name]
        if spec.kind == "checkbox":
            form.pop(name, None)
            if value is True or (isinstance(value, str) and value.lower() in {"true", "on", "yes"}):
                form[name] = "on"
        elif isinstance(value, list):
            form[name] = ", ".join(str(v) for v in value)
        else:
            form[name] = str(value)
    return form


def form_values(node: BaseModel) -> dict[str, str]:
    """A node's editable fields as editor form values (for undo snapshots)."""
    return _form(node, {})


def _check_locked(doc: ResumeDocument, settings: ResumeSettings, patch: EditPatch) -> None:
    section_id = edit.section_of(doc, patch.target_id)
    if section_id is not None and section_id in settings.locked_section_ids:
        raise PatchError("It targets a locked section, which the AI may not edit.")


# --- validate / apply / undo ---------------------------------------------------------------


def apply_patch(
    doc: ResumeDocument, settings: ResumeSettings, patch: EditPatch
) -> tuple[ResumeDocument, dict[str, Any]]:
    """Apply one patch. Returns (new document, undo record). Raises PatchError."""
    _check_locked(doc, settings, patch)
    try:
        if patch.op == "replace":
            node = _node(doc, patch.target_id)
            if not patch.fields:
                raise PatchError("It doesn't say what to change.")
            before = form_values(node)
            new_doc = edit.update_fields(doc, patch.target_id, _form(node, patch.fields))
            after = form_values(_node(new_doc, patch.target_id))
            return new_doc, {
                "kind": "replace",
                "node_id": str(patch.target_id),
                "before": before,
                "after": after,
            }

        if patch.op == "insert":
            _node(doc, patch.target_id)
            new_doc, child_id = edit.add_child(doc, patch.target_id)
            child = _node(new_doc, child_id)
            new_doc = edit.update_fields(new_doc, child_id, _form(child, patch.fields))
            for text in patch.bullets:
                if not hasattr(child, "bullets"):
                    raise PatchError("Bullets can only be added to an entry that has bullets.")
                new_doc, bullet_id = edit.add_child(new_doc, child_id)
                new_doc = edit.update_fields(new_doc, bullet_id, {"text": text})
            return new_doc, {"kind": "insert", "node_id": str(child_id)}

        node = _node(doc, patch.target_id)
        parent_id, index = edit.locate_parent(doc, patch.target_id)
        new_doc = edit.delete(doc, patch.target_id)
        return new_doc, {
            "kind": "delete",
            "parent_id": str(parent_id) if parent_id else None,
            "index": index,
            "node": node.model_dump(mode="json"),
        }
    except PatchError:
        raise
    except edit.InvalidField as exc:
        raise PatchError(f"The suggested value isn't valid ({exc}).") from exc
    except edit.NodeNotFound as exc:
        raise PatchError("It refers to something that's no longer in the resume.") from exc
    except (edit.EditError, ValidationError) as exc:
        raise PatchError("That change doesn't fit the resume's structure.") from exc


def undo_patch(doc: ResumeDocument, undo: dict[str, Any]) -> ResumeDocument:
    """Reverse an applied patch. Raises PatchError if the user changed it since."""
    kind = undo["kind"]
    try:
        if kind == "replace":
            node_id = uuid.UUID(undo["node_id"])
            node = _node(doc, node_id)
            current = form_values(node)
            if any(current.get(k) != v for k, v in undo["after"].items()) or (
                set(current) - set(undo["after"])
            ):
                raise PatchError(
                    "You've edited this since it was applied, so it can't be undone automatically."
                )
            return edit.update_fields(doc, node_id, undo["before"])
        if kind == "insert":
            node_id = uuid.UUID(undo["node_id"])
            if doc.find(node_id) is None:
                return doc  # already removed by the user
            return edit.delete(doc, node_id)
        if kind == "delete":
            parent = uuid.UUID(undo["parent_id"]) if undo["parent_id"] else None
            node_id = uuid.UUID(undo["node"]["id"])
            if doc.find(node_id) is not None:
                return doc  # already back
            return edit.insert_node(doc, parent, int(undo["index"]), undo["node"])
    except PatchError:
        raise
    except (edit.EditError, ValidationError) as exc:
        raise PatchError("The resume has changed too much to undo this automatically.") from exc
    raise PatchError("Unknown change type.")


def validate_patch(doc: ResumeDocument, settings: ResumeSettings, patch: EditPatch) -> str:
    """'' if the patch applies cleanly to ``doc``, else a user-readable reason."""
    try:
        apply_patch(doc, settings, patch)
    except PatchError as exc:
        return str(exc)
    return ""


# --- describing a patch for review ---------------------------------------------------------


def _word_diff(old: str, new: str) -> Markup:
    a, b = old.split(), new.split()
    out: list[str] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if tag == "equal":
            out.append(str(escape(" ".join(a[i1:i2]))))
            continue
        if i2 > i1:
            out.append(f"<del>{escape(' '.join(a[i1:i2]))}</del>")
        if j2 > j1:
            out.append(f"<ins>{escape(' '.join(b[j1:j2]))}</ins>")
    return Markup(" ".join(out))  # noqa: S704 - every piece escaped above


def describe_node(node: BaseModel | dict[str, Any]) -> str:
    data = node.model_dump(mode="json") if isinstance(node, BaseModel) else node
    parts = [
        str(v)
        for k, v in data.items()
        if k not in {"id", "type", "entries", "bullets", "links", "current"}
        and v not in ("", None, [])
    ]
    line = " · ".join(p if not isinstance(p, list) else ", ".join(p) for p in parts)
    bullets = [b["text"] for b in data.get("bullets", [])]
    return line + "".join(f"\n• {b}" for b in bullets)


def review_rows(
    doc: ResumeDocument, settings: ResumeSettings, patch: EditPatch, undo: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """Rows for the diff view: [{label, diff}] where diff is escaped HTML with <ins>/<del>."""
    if patch.op == "replace":
        node = doc.find(patch.target_id)
        if undo is not None:  # applied (or undone): show what actually changed
            before, after = undo["before"], undo["after"]
        elif node is None:
            return [{"label": "", "diff": Markup("<em>No longer in the resume.</em>")}]
        else:
            before = form_values(node)
            try:
                after = form_values(_node(apply_patch(doc, settings, patch)[0], patch.target_id))
            except PatchError:
                after = {**before, **{k: str(v) for k, v in patch.fields.items()}}
        labels = {s.name: s.label for s in specs_for(node)} if node is not None else {}
        return [
            {
                "label": labels.get(k, k.replace("_", " ").capitalize()),
                "diff": _word_diff(before.get(k, ""), after.get(k, "")),
            }
            for k in after
            if before.get(k, "") != after.get(k, "")
        ]
    if patch.op == "insert":
        values = [str(v) for v in patch.fields.values() if v not in ("", None, False, [])]
        text = "\n".join([" · ".join(values), *(f"• {b}" for b in patch.bullets)]).strip()
        return [{"label": "Add", "diff": Markup(f"<ins>{escape(text)}</ins>")}]  # noqa: S704
    node = doc.find(patch.target_id)
    removed: BaseModel | dict[str, Any] | None = (
        node if node is not None else (undo or {}).get("node")
    )
    text = describe_node(removed) if removed is not None else ""
    return [{"label": "Remove", "diff": Markup(f"<del>{escape(text)}</del>")}]  # noqa: S704
