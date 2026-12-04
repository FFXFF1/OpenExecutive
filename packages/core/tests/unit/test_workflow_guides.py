"""Built-in workflows follow guides from the knowledge library; playbooks are retired."""
from __future__ import annotations

import inspect
import os
import re
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("ANTHROPIC_API_KEY", "sk-test-not-used")

from openexecutive.knowledge import retired_playbooks as rp  # noqa: E402
from openexecutive.knowledge.loader import BUILTIN_KNOWLEDGE_PATH  # noqa: E402
from openexecutive.knowledge.shipped_manifest import SHIPPED_BUILTIN_FILES  # noqa: E402
from openexecutive.knowledge.store import ChromaDBStore  # noqa: E402
from openexecutive.workflows import (  # noqa: E402
    WORKFLOW_REGISTRY,
    competitive_teardown,
    exec_search_brief,
    fundraising_prep,
    guides,
    mbr,
)
from openexecutive.workflows import dynamic as dyn  # noqa: E402
from openexecutive.workflows.dynamic import DynamicWorkflow  # noqa: E402
from openexecutive.workflows.dynamic_models import (  # noqa: E402
    DynamicWorkflowDef,
    validate_definition,
)

EXPECTED = {
    "board_prep": ("board-prep-deck",),
    "quarterly_plan": ("quarterly-okr-set", "quarterly-forecast"),
    "mbr": ("monthly-business-review",),
    "competitive_teardown": ("competitive-teardown",),
    "fundraising_prep": ("fundraise-narrative",),
    "exec_search_brief": ("role-scorecard",),
    "weekly_review": ("weekly-review",),
}


def test_builtins_declare_the_expected_guides() -> None:
    declared = {n: wf.guides for n, wf in WORKFLOW_REGISTRY.items() if wf.guides}
    assert declared == EXPECTED


def test_declared_guides_ship_and_match_what_run_loads() -> None:
    for name, wf in WORKFLOW_REGISTRY.items():
        source = inspect.getsource(inspect.getmodule(type(wf)))  # type: ignore[arg-type]
        loaded = set(re.findall(r'load_guide\("([^"]+)"\)', source))
        assert loaded == set(wf.guides), name
        for guide in wf.guides:
            path = guides.guide_path(guide)
            assert path is not None, guide
            rel = path.relative_to(BUILTIN_KNOWLEDGE_PATH).as_posix()
            assert rel in SHIPPED_BUILTIN_FILES, rel
            assert guides.load_guide(guide).startswith("# "), guide


def test_guides_are_plain_knowledge_docs() -> None:
    """No playbook header block is left on a shipped doc, and none lives apart."""
    assert not (BUILTIN_KNOWLEDGE_PATH / "skills").exists()
    for rel in SHIPPED_BUILTIN_FILES:
        assert not rel.startswith("skills/"), rel
        if rel.startswith("failures/"):
            continue  # Notes on failed companies keep their header block.
        text = (BUILTIN_KNOWLEDGE_PATH / rel).read_text(encoding="utf-8")
        assert not text.startswith("---"), rel


def test_load_guide_misses_and_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    assert guides.load_guide("never-existed") == ""
    assert guides.load_guide("../escape") == ""
    assert guides.load_guide("") == ""
    # Notes on failed companies are knowledge, not guides.
    failure = next((BUILTIN_KNOWLEDGE_PATH / "failures").rglob("*.md"))
    assert guides.load_guide(failure.stem) == ""

    def boom(name: str, root: Path | None = None) -> Any:
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(guides, "guide_path", boom)
    assert guides.load_guide("weekly-review") == ""


def test_guide_clause() -> None:
    assert guides.guide_clause("", "Follow") == ""
    assert guides.guide_clause("  \n", "Follow") == ""
    assert guides.guide_clause("steps", "Follow this") == "\n\nFollow this:\n\nsteps"


@pytest.mark.parametrize(
    ("module", "ctx_cls", "builders"),
    [
        (mbr, "_MBRContext",
         ["_build_financial_summary_prompt", "_build_kpi_prompt", "_build_function_prompt"]),
        (competitive_teardown, "_CTCtx",
         ["_build_positioning_prompt", "_build_product_prompt",
          "_build_counter_prompt", "_build_battlecard_prompt"]),
        (fundraising_prep, "_FundraisingPrepContext", ["_build_narrative_prompt"]),
        (exec_search_brief, "_ESCtx", ["_build_profile_prompt"]),
    ],
)
def test_wired_prompts_carry_the_guide(module: Any, ctx_cls: str, builders: list[str]) -> None:
    wf = next(w for w in WORKFLOW_REGISTRY.values() if inspect.getmodule(type(w)) is module)
    ctx = getattr(module, ctx_cls)(wf.input_model()(**wf.sample_inputs()))
    for builder in builders:
        ctx.guide = "GUIDE-MARKER"
        assert getattr(module, builder)(ctx).endswith("GUIDE-MARKER"), builder
        ctx.guide = ""
        assert "GUIDE-MARKER" not in getattr(module, builder)(ctx), builder


def test_meta_no_longer_names_playbooks() -> None:
    for wf in WORKFLOW_REGISTRY.values():
        dumped = wf.meta().model_dump()
        assert "playbooks" not in dumped and "quick" not in dumped


def _dyn_def(playbook: str) -> DynamicWorkflowDef:
    return DynamicWorkflowDef.model_validate({
        "name": "weekly_watch",
        "title": "Weekly Watch",
        "input_fields": [{"name": "topic", "label": "Topic"}],
        "steps": [
            {"kind": "specialist", "id": "research", "title": "Research",
             "specialist": "cso", "goal": "Analyze {topic}.", "playbook": playbook},
            {"kind": "synthesis", "id": "assemble", "title": "Assemble"},
        ],
    })


def test_a_saved_step_naming_a_playbook_still_validates() -> None:
    for name in ("monthly-business-review", "our-own-thing"):
        assert not [e for e in validate_definition(_dyn_def(name)) if "playbook" in e]


async def _run_dyn(monkeypatch: pytest.MonkeyPatch, playbook: str) -> tuple[list[Any], list[Any]]:
    calls: list[dict[str, Any]] = []

    async def fake_route(**kwargs: Any) -> str:
        calls.append(kwargs)
        return "section"

    profile = MagicMock()
    profile.is_empty.return_value = True
    monkeypatch.setattr(dyn, "load_or_create_profile", lambda: profile)
    monkeypatch.setattr(dyn, "route_to_specialist", fake_route)
    wf = DynamicWorkflow(_dyn_def(playbook))
    events = [e async for e in wf.run(inputs=wf.input_model()(topic="pricing"), store=MagicMock())]
    return calls, events


@pytest.mark.asyncio
async def test_a_saved_step_naming_a_shipped_guide_follows_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Braces in a guide must not be treated as input placeholders.
    monkeypatch.setattr(dyn, "load_guide", lambda name: f"Use {{braces}} from {name}")
    calls, events = await _run_dyn(monkeypatch, "monthly-business-review")
    assert not [e for e in events if e.type == "error"]
    assert calls[0]["query"] == (
        "Analyze pricing.\n\nFollow this guide:\n\nUse {braces} from monthly-business-review"
    )


@pytest.mark.asyncio
async def test_a_saved_step_naming_a_gone_playbook_says_so_and_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls, events = await _run_dyn(monkeypatch, "our-own-thing")
    assert calls[0]["query"] == "Analyze pricing."
    notes = [e.summary for e in events if e.type == "progress"]
    assert any("no longer follows 'our-own-thing'" in (n or "") for n in notes)


# --------------------------------------------------------------------------- #
# A company's own playbooks move into its documents
# --------------------------------------------------------------------------- #


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_company_playbooks_move_into_documents(tmp_path: Path) -> None:
    company = tmp_path / "company"
    _write(
        company / "skills" / "finance" / "close-checklist.md",
        "---\nname: close-checklist\ndescription: How we close the month\n"
        "when_to_use: w\ncategory: finance\n---\n\n1. Reconcile\n2. Accrue\n",
    )
    _write(
        company / "skills" / "board" / "board-prep-deck.md",
        "---\nname: board-prep-deck\ndescription: d\nwhen_to_use: w\n"
        "category: board\ncustomizes_builtin: true\n---\n\n# Our board deck\n\nTen slides.\n",
    )
    _write(company / "skills" / ".hidden.yaml", "hidden: [market-sizing]\n")
    _write(company / "docs" / "board-prep-deck.md", "someone's upload\n")

    written = rp.move_company_playbooks(company)

    assert sorted(p.name for p in written) == ["board-prep-deck-playbook.md", "close-checklist.md"]
    assert (company / "docs" / "close-checklist.md").read_text() == (
        "# Close checklist\n\nHow we close the month\n\n1. Reconcile\n2. Accrue\n"
    )
    assert (company / "docs" / "board-prep-deck-playbook.md").read_text() == (
        "# Our board deck\n\nTen slides.\n"
    )
    # The upload of the same name is untouched, and the old folder is gone.
    assert (company / "docs" / "board-prep-deck.md").read_text() == "someone's upload\n"
    assert not (company / "skills").exists()
    # A second boot has nothing to do.
    assert rp.move_company_playbooks(company) == []


def test_a_playbook_that_cannot_move_stays_for_next_boot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    company = tmp_path / "company"
    _write(company / "skills" / "general" / "a.md", "# A\n")
    _write(company / "skills" / "general" / "b.md", "# B\n")
    real = rp._as_document

    def flaky(name: str, text: str) -> str:
        if name == "b":
            raise OSError("nope")
        return real(name, text)

    monkeypatch.setattr(rp, "_as_document", flaky)
    written = rp.move_company_playbooks(company)
    assert [p.name for p in written] == ["a.md"]
    assert (company / "skills" / "general" / "b.md").exists()


def test_retire_playbooks_drops_the_old_index(tmp_path: Path) -> None:
    store = ChromaDBStore(persist_directory=str(tmp_path / "chroma"))
    store.add_documents(
        texts=["x"], metadatas=[{"source": "builtin"}], ids=["one"], collection=rp.OLD_COLLECTION
    )
    assert store.collection_exists(rp.OLD_COLLECTION)
    assert rp.retire_playbooks(store, tmp_path / "company") == 0
    assert not store.collection_exists(rp.OLD_COLLECTION)
    # Nothing to drop the second time.
    assert rp.retire_playbooks(store, tmp_path / "company") == 0


def test_a_link_in_the_playbooks_folder_is_never_read(tmp_path: Path) -> None:
    company = tmp_path / "company"
    secret = tmp_path / "elsewhere.md"
    secret.write_text("not a playbook\n", encoding="utf-8")
    (company / "skills" / "general").mkdir(parents=True)
    (company / "skills" / "general" / "linked.md").symlink_to(secret)
    assert rp.move_company_playbooks(company) == []
    assert not (company / "docs" / "linked.md").exists()
    assert secret.read_text() == "not a playbook\n"


def test_a_saved_action_step_runs_without_the_retired_playbook_lookups() -> None:
    from openexecutive.workflows.dynamic import _steps_fingerprint

    raw = {
        "name": "weekly_watch",
        "title": "Weekly Watch",
        "steps": [
            {"kind": "action", "id": "act", "title": "Act", "goal": "Do it.",
             "tools": ["oe__load_skill", "oe__search_skills", "oe__draft_artifact"]},
        ],
    }
    defn = DynamicWorkflowDef.model_validate(raw)
    step = defn.steps[0]
    assert step.usable_tools == ["oe__draft_artifact"]  # type: ignore[union-attr]
    # The saved list is kept, so a run parked before the upgrade still matches.
    assert step.tools == raw["steps"][0]["tools"]  # type: ignore[union-attr,index]
    assert _steps_fingerprint(defn) == _steps_fingerprint(DynamicWorkflowDef.model_validate(raw))


@pytest.mark.asyncio
async def test_a_run_no_longer_fails_over_a_retired_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    from openexecutive.workflows import tool_catalog

    seen: list[list[str]] = []

    async def fake_resolve(names: list[str]) -> dict[str, Any]:
        seen.append(list(names))
        return {n: object() for n in names}

    monkeypatch.setattr(tool_catalog, "resolve", fake_resolve)
    defn = DynamicWorkflowDef.model_validate({
        "name": "weekly_watch",
        "title": "Weekly Watch",
        "steps": [
            {"kind": "action", "id": "act", "title": "Act", "goal": "Do it.",
             "tools": ["oe__load_skill", "oe__draft_artifact"]},
        ],
    })
    assert await tool_catalog.unavailable_step_tools(defn) == []
    assert seen == [["oe__draft_artifact"]]


def test_a_company_keeps_following_its_own_playbook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    import openexecutive.config as config

    company = tmp_path / "company"
    monkeypatch.setattr(
        config, "get_settings", lambda: SimpleNamespace(company_profile_path=company / "profile.yaml")
    )
    _write(
        company / "skills" / "board" / "board-prep-deck.md",
        "---\nname: board-prep-deck\ndescription: d\nwhen_to_use: w\ncategory: board\n"
        "customizes_builtin: true\n---\n\n# Our board deck\n\nTen slides.\n",
    )
    _write(company / "skills" / ".hidden.yaml", "hidden: [weekly-review]\n")
    _write(company / "skills" / "general" / "our-own.md", "---\nname: our-own\ndescription: d\n---\n\n# Ours\n")
    rp.move_company_playbooks(company)

    assert guides.load_guide("board-prep-deck") == "# Our board deck\n\nTen slides."
    # A shipped one it had hidden is followed again: nothing could turn it back on.
    assert guides.load_guide("weekly-review").startswith("#")
    assert "hidden" not in rp.read_record(company / "docs")
    # A shipped guide the company never touched is still the shipped one.
    assert guides.load_guide("role-scorecard").startswith("# Role Scorecard")
    # Every moved playbook is recorded, so a saved step naming it still follows it.
    assert rp.read_record(company / "docs")["followed"] == {
        "board-prep-deck": "board-prep-deck.md",
        "our-own": "our-own.md",
    }
    assert guides.load_guide("our-own") == "# Ours"

    # Deleting the moved document brings the shipped guide back.
    (company / "docs" / "board-prep-deck.md").unlink()
    assert guides.load_guide("board-prep-deck").startswith("# Board Prep Deck")


def test_a_playbook_that_cannot_be_removed_is_not_copied_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    company = tmp_path / "company"
    _write(company / "skills" / "general" / "a.md", "---\nname: a\ndescription: d\n---\n\n# A\n")

    def stuck(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError("read-only")

    monkeypatch.setattr(Path, "unlink", stuck)
    for _ in range(3):
        rp.move_company_playbooks(company)
    assert sorted(p.name for p in (company / "docs").iterdir()) == [rp.RECORD_NAME, "a.md"]


def test_a_wrapped_description_is_kept_whole() -> None:
    text = (
        "---\nname: sales-qbr\ndescription: 'How we run the quarterly business review with enterprise customers:\n"
        "  pre-read, exec sponsor prep'\nwhen_to_use: w\ncategory: sales\n---\n\nSteps.\n"
    )
    assert rp._as_document("sales-qbr", text) == (
        "# Sales qbr\n\nHow we run the quarterly business review with enterprise customers: "
        "pre-read, exec sponsor prep\n\nSteps.\n"
    )


@pytest.mark.asyncio
async def test_a_saved_step_keeps_following_the_companys_own_playbook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    import openexecutive.config as config

    company = tmp_path / "company"
    monkeypatch.setattr(
        config, "get_settings", lambda: SimpleNamespace(company_profile_path=company / "profile.yaml")
    )
    _write(company / "skills" / "sales" / "our-own-thing.md", "---\nname: our-own-thing\ndescription: d\n---\n\n# Our QBR\n\nPre-read first.\n")
    rp.move_company_playbooks(company)
    calls, events = await _run_dyn(monkeypatch, "our-own-thing")
    assert calls[0]["query"] == "Analyze pricing.\n\nFollow this guide:\n\n# Our QBR\n\nPre-read first."
    assert not [e for e in events if e.type == "progress"]


@pytest.mark.asyncio
async def test_a_restored_slot_indexes_its_moved_playbooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The move runs before the restored documents are indexed."""
    from types import SimpleNamespace

    from openexecutive.clients import slots
    from openexecutive.knowledge import (
        confluence_sync,
        drive_sync,
        loader,
        notion_sync,
        onedrive_sync,
    )
    from openexecutive.knowledge import store as store_mod

    company = tmp_path / "company"
    _write(company / "skills" / "board" / "x.md", "# X\n")
    indexed: list[str] = []

    async def fake_ingest(path: Path, store: Any, **_: Any) -> int:
        indexed.append(path.name)
        return 1

    monkeypatch.setattr(store_mod, "ChromaDBStore", MagicMock())
    monkeypatch.setattr(loader, "ingest_file", fake_ingest)
    for mod in (notion_sync, drive_sync, onedrive_sync, confluence_sync):
        monkeypatch.setattr(mod, "reset_local_state", lambda **_: None)
    settings = SimpleNamespace(
        company_profile_path=company / "profile.yaml", vector_store_path=str(tmp_path / "v")
    )
    assert await slots._rebuild_vector_state(settings, None) == 1
    assert indexed == ["x.md"]


def test_the_record_is_written_before_a_playbook_goes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    company = tmp_path / "company"
    _write(company / "skills" / "board" / "board-prep-deck.md", "---\nname: board-prep-deck\ndescription: d\n---\n\n# Our board deck\n")
    real_unlink = Path.unlink

    def stopped(self: Path, missing_ok: bool = False) -> None:
        if self.name == "board-prep-deck.md" and "skills" in self.parts:
            # What the record holds when the boot stops right here.
            assert rp.read_record(company / "docs")["followed"] == {
                "board-prep-deck": "board-prep-deck.md"
            }
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", stopped)
    assert [p.name for p in rp.move_company_playbooks(company)] == ["board-prep-deck.md"]
    assert not (company / "docs" / f"{rp.RECORD_NAME}.tmp").exists()


def test_a_step_with_only_retired_lookups_does_not_save() -> None:
    from openexecutive.workflows.dynamic_models import validate_definition

    defn = DynamicWorkflowDef.model_validate({
        "name": "weekly_watch",
        "title": "Weekly Watch",
        "steps": [
            {"kind": "action", "id": "act", "title": "Act", "goal": "Do it.",
             "tools": ["oe__load_skill"]},
        ],
    })
    assert any("must name at least one tool" in e for e in validate_definition(defn))


def test_a_removed_document_is_no_longer_followed(tmp_path: Path) -> None:
    company = tmp_path / "company"
    _write(company / "skills" / "general" / "weekly-review.md", "---\nname: weekly-review\ndescription: d\n---\n\n# Ours\n")
    _write(company / "skills" / "general" / "our-own.md", "---\nname: our-own\ndescription: d\n---\n\n# Own\n")
    rp.move_company_playbooks(company)
    docs = company / "docs"
    rp.forget_document(docs, "weekly-review.md", "e1")
    assert rp.read_record(docs)["followed"] == {"our-own": "our-own.md"}
    # Nothing recorded under that name: nothing to write.
    rp.forget_document(docs, "never-followed.md", "e2")
    assert rp.read_record(docs)["removed"] == {"e1": {"weekly-review": "weekly-review.md"}}
    # Putting back some other copy of that name follows nothing.
    rp.remember_document(docs, "e9")
    assert rp.read_record(docs)["followed"] == {"our-own": "our-own.md"}
    # Putting back the copy kept at removal follows it again.
    rp.remember_document(docs, "e1")
    assert rp.read_record(docs)["followed"] == {
        "our-own": "our-own.md", "weekly-review": "weekly-review.md"
    }
    assert rp.read_record(docs)["removed"] == {}


def test_an_added_doc_never_stands_in_for_a_shipped_guide(tmp_path: Path) -> None:
    root = tmp_path / "builtin"
    # Shipped under finance/; an upload of the same name in board/ sorts first.
    _write(root / "board" / "monthly-business-review.md", "# Not the guide\n")
    _write(root / "finance" / "monthly-business-review.md", "# The guide\n")
    assert guides.guide_path("monthly-business-review", root=root) == (
        root / "finance" / "monthly-business-review.md"
    )
    # A name that only an upload has is no guide at all.
    _write(root / "board" / "our-notes.md", "# Ours\n")
    assert guides.guide_path("our-notes", root=root) is None


def test_a_guide_in_review_or_rejected_is_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openexecutive.knowledge import review_store

    db = tmp_path / "review.db"
    review_store.ReviewStore.initialize_db(db)
    monkeypatch.setattr(
        review_store.ReviewStore, "__init__", lambda self, db_path=db: setattr(self, "_db_path", db)
    )
    monkeypatch.setattr(guides, "_company_version", lambda name: None)
    path = guides.guide_path("monthly-business-review")
    assert path is not None
    assert guides.load_guide("monthly-business-review")
    monkeypatch.setattr(
        review_store.ReviewStore,
        "get_withheld_keys",
        lambda self, ct: {(path.parent.name, path.name)},
    )
    assert guides.load_guide("monthly-business-review") == ""


def test_only_a_playbook_that_took_effect_is_followed(tmp_path: Path) -> None:
    company = tmp_path / "company"
    # A half-finished edit with a broken header never took effect.
    _write(company / "skills" / "board" / "board-prep-deck.md", "---\nname: [oops\n---\n\n# Draft\n")
    # Two of one name: the first in order was the one used.
    _write(company / "skills" / "finance" / "foo.md", "---\nname: foo\ndescription: d\n---\n\n# First\n")
    _write(company / "skills" / "strategy" / "foo.md", "---\nname: foo\ndescription: d\n---\n\n# Second\n")
    rp.move_company_playbooks(company)
    docs = company / "docs"
    # Nothing is lost: each is kept as a document.
    assert sorted(p.name for p in docs.glob("*.md")) == [
        "board-prep-deck.md", "foo-playbook.md", "foo.md"
    ]
    assert rp.read_record(docs)["followed"] == {"foo": "foo.md"}
    assert (docs / "foo.md").read_text().startswith("# First")
