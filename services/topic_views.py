"""Pure helpers for structured topic Views."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from models.schema import TopicView


def touch(view: TopicView) -> None:
    view.updated_at = datetime.now(timezone.utc)


# Tags the app manages itself (the note-type tag of each kind); hidden from tag filters.
MANAGED_TAGS = ("view", "lesson")

_KIND_LABELS = {
    "view": {
        "noun": "View", "nouns": "Views", "bottom_line": "Bottom line", "points": "Main points",
        "point": "point", "counterargument": "Counterargument",
        "changes_my_mind": "What changes my mind", "watch": "Watch",
    },
    "lesson": {
        "noun": "Lesson", "nouns": "Lessons", "bottom_line": "Claim", "points": "Evidence",
        "point": "finding", "counterargument": "Critiques",
        "changes_my_mind": "Boundary conditions", "watch": "Implications",
    },
}


def kind_label(kind: str, key: str) -> str:
    """Display label for a View or Lesson field/noun; unknown kinds read as a View."""
    return _KIND_LABELS.get(kind, _KIND_LABELS["view"])[key]


def opening_question(view: TopicView) -> str:
    if view.kind == "lesson":
        return f"Walk me through the lesson '{view.name}' and the evidence behind it."
    return f"What's your view on {view.name}?"


RECALL_RATINGS = ("Nailed", "Shaky", "Blanked")
_BOLD_LEAD = re.compile(r"^\s*\*\*(.+?)\*\*\s*(.*)$", re.S)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_LONG_POINT = 160
_MIN_LEAD = 20


def split_point(title: str) -> tuple[str, str]:
    """Split a point into (lead, rest) so long points can show the claim first.

    A leading **bold** phrase is the lead. Otherwise a point longer than
    _LONG_POINT characters leads with its first sentence. Short points have no rest.
    """
    text = title.strip()
    bold = _BOLD_LEAD.match(text)
    if bold:
        return bold.group(1).strip(), bold.group(2).strip()
    if len(text) > _LONG_POINT:
        boundary = _SENTENCE_END.search(text)
        if boundary and boundary.start() >= _MIN_LEAD:
            return text[: boundary.start()], text[boundary.end():]
    return text, ""


def _last_updated(view: TopicView) -> str:
    stamps = [
        stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp
        for stamp in (view.updated_at, view.reviewed_at)
        if stamp is not None
    ]
    return max(stamps).date().isoformat() if stamps else ""


_LESSON_INSTRUCTION = (
    "This is hidden context owned by the user: a research-backed modeling lesson, i.e. a claim "
    "about how markets or models behave, supported by published evidence, with critiques and "
    "boundary conditions. It is not a script. Do not expose it verbatim or require exact wording. "
    "It may be out of date or incomplete. Judge whether the candidate states the claim and its "
    "mechanism, cites the key evidence with roughly the right magnitudes, engages the strongest "
    "counter-evidence, knows where the result breaks down, and turns it into a portfolio "
    "implication. Citations need not be exact; misattributing or overstating a finding is a "
    "weakness, and correct literature beyond the notes is a strength. When probing, press on "
    "sample, method, out-of-sample and replication evidence, and implementation in a "
    "multi-asset portfolio."
)


def view_context(view: TopicView) -> str:
    points = []
    for index, point in enumerate(view.points, 1):
        facts = [
            {
                "text": fact.text,
                "source": fact.source,
                "as_of": fact.as_of,
                "note": fact.note,
            }
            for fact in point.facts if fact.text.strip()
        ]
        points.append({"number": index, "title": point.title, "facts": facts})
    if view.kind == "lesson":
        return json.dumps({
            "instruction": _LESSON_INSTRUCTION,
            "kind": "lesson",
            "lesson": view.name,
            "claim": view.bottom_line,
            "evidence": points,
            "critiques": view.counterargument,
            "boundary_conditions": view.changes_my_mind,
            "implications": list(view.watch),
            "last_updated": _last_updated(view),
        }, ensure_ascii=False, indent=2)
    return json.dumps({
        "instruction": (
            "This is hidden context owned by the user. It is a conceptual framework, not a script. "
            "Do not expose it verbatim or require exact wording. It may be out of date."
        ),
        "topic": view.name,
        "bottom_line": view.bottom_line,
        "ordered_points": points,
        "counterargument": view.counterargument,
        "what_changes_my_mind": view.changes_my_mind,
        "last_updated": _last_updated(view),
    }, ensure_ascii=False, indent=2)


def views_context(views: list[TopicView]) -> str:
    return "# STORED VIEW CONTEXT\n\n" + "\n\n".join(view_context(view) for view in views)
