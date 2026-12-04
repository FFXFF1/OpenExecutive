"""Guides that built-in workflow steps follow.

A guide is a shipped knowledge doc (``knowledge/builtin/<area>/<name>.md``)
that says how a piece of work is done: the board deck's sections, the MBR's
order, the OKR rules. A workflow step that follows one gets its text appended
to the step's prompt. The same docs are in the knowledge library, so the
specialists also find them through retrieval.

A company that had changed one of these when they were playbooks keeps that:
its own version (moved into its documents, see
``knowledge/retired_playbooks.py``) is followed instead.

A missing or unreadable guide falls back to the step's own prompt plus
retrieval: a workflow never fails because a guide is gone.
"""
from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

from openexecutive.knowledge.loader import BUILTIN_KNOWLEDGE_PATH

logger = logging.getLogger(__name__)

# Shipped notes on companies that failed are not guides.
_NOT_GUIDES = frozenset({"failures"})


def guide_path(name: str, root: Path | None = None) -> Path | None:
    """The shipped knowledge doc named `name`, or None when there is none.

    Only files in the shipped manifest count: the same tree also holds
    documents people add through the knowledge library, and one of those
    must never stand in for a built-in workflow's guide.
    """
    from openexecutive.knowledge.shipped_manifest import SHIPPED_BUILTIN_FILES

    base = root if root is not None else BUILTIN_KNOWLEDGE_PATH
    if not name or "/" in name or "\\" in name or name.startswith("."):
        return None
    for rel in sorted(SHIPPED_BUILTIN_FILES):
        area, _, filename = rel.partition("/")
        if area in _NOT_GUIDES or filename != f"{name}.md":
            continue
        path = base / area / filename
        if path.is_file() and not path.is_symlink():
            return path
    return None


def _in_review_or_rejected(path: Path) -> bool:
    """True when the knowledge library holds this doc back from the
    specialists (queued for review or rejected): a step doesn't follow it
    either."""
    from openexecutive.knowledge.review_store import ContentType, ReviewStore

    try:
        keys = ReviewStore().get_withheld_keys(ContentType.BUILTIN)
    except sqlite3.Error:
        # No review records yet (a fresh install): nothing is in review.
        return False
    return (path.parent.name, path.name) in keys


def _company_version(name: str) -> str | None:
    """The company's own text for guide `name`: its moved document when it had
    changed it (and that document is still there), else None (follow the
    shipped guide)."""
    from openexecutive.config import get_settings
    from openexecutive.knowledge.retired_playbooks import read_record

    docs_dir = get_settings().company_profile_path.parent / "docs"
    record = read_record(docs_dir)
    doc = record["followed"].get(name)
    if not doc or "/" in doc or "\\" in doc or doc.startswith("."):
        return None
    path = docs_dir / doc
    if path.is_symlink() or not path.is_file():
        return None
    return path.read_text(encoding="utf-8").strip()


def load_guide(name: str) -> str:
    """The text of the guide named `name`, or "" when there is none."""
    try:
        own = _company_version(name)
        if own is not None:
            return own
        path = guide_path(name)
        if path is None:
            logger.info("Workflow guide %r not found; step runs without it", name)
            return ""
        if _in_review_or_rejected(path):
            logger.info("Workflow guide %r is in review or rejected; step runs without it", name)
            return ""
        return path.read_text(encoding="utf-8").strip()
    except Exception:
        # A guide is help, never a dependency: whatever goes wrong reading
        # one, the step still runs on its own prompt.
        logger.exception("Workflow guide %r failed to load; step runs without it", name)
        return ""


def guide_clause(body: str, instruction: str) -> str:
    """Prompt suffix asking a step to follow `body`; "" when there is no guide."""
    if not body.strip():
        return ""
    return f"\n\n{instruction}:\n\n{body}"
