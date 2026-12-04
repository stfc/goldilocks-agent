"""DFT Workbench chat tools, run on the agent server (#142).

The first half pins the contract `graph.py`'s `call_tool` relies on. The
second runs the tools themselves on a chat's draft, against goldilocks-core's
recorded answers (`app/src/__fixtures__/core`) and a real database -- with
no browser, which is what moving them to the server was for.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from langchain_core.messages import HumanMessage

from goldilocks_agent import store
from goldilocks_agent.core_api import CoreApi
from goldilocks_agent.tools.context import ToolContext
from goldilocks_agent.tools.dft_workbench import (
    CONFIRMATION_LABELS,
    CONFIRMATION_REQUIRED,
    CONTEXT_TOOLS,
    ORIGIN_AUDITED,
    TOOL_DISPATCH,
    TOOL_SCHEMA,
    ranking,
)
from goldilocks_agent.tools.dft_workbench.bundles import bundle_path

FIXTURES = Path(__file__).resolve().parents[2] / "app" / "src" / "__fixtures__" / "core"


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())


# --- The contract ------------------------------------------------------------


def _parameters(name: str) -> dict:
    by_name = {entry["function"]["name"]: entry for entry in TOOL_SCHEMA}
    return by_name[name]["function"]["parameters"]


def test_every_tool_works_on_the_chat_itself() -> None:
    schema_names = {entry["function"]["name"] for entry in TOOL_SCHEMA}
    assert schema_names == set(TOOL_DISPATCH) == CONTEXT_TOOLS


def test_only_the_ranking_needs_a_confirmation_card() -> None:
    # The ranking runs mMACE on core's GPU queue (#201), as MLIP Playground's
    # runs do. Nothing else here is consequential until the user clicks a
    # Download button, which browsers already force to be a direct click
    # (tool.py's CONFIRMATION_REQUIRED comment, 2026-09-25).
    assert {"dft_rank_magnetic_orderings"} == CONFIRMATION_REQUIRED
    assert set(CONFIRMATION_LABELS) == CONFIRMATION_REQUIRED
    assert "mMACE" in CONFIRMATION_LABELS["dft_rank_magnetic_orderings"]({})


def test_review_and_download_bundle_take_no_parameters() -> None:
    # They act on the chat's draft, which dft_set and the panel change.
    assert _parameters("dft_review")["properties"] == {}
    assert _parameters("dft_download_bundle")["properties"] == {}


def test_open_structure_takes_a_file_name_not_file_content() -> None:
    # #73: the model names a structure file in the chat and the server reads
    # it -- re-typing the file into the call was slow and smaller models
    # silently truncated or altered it.
    parameters = _parameters("dft_open_structure")
    assert set(parameters["properties"]) == {"file_name"}
    assert parameters["required"] == ["file_name"]
    assert parameters["additionalProperties"] is False


def test_set_takes_any_setting_keyed_by_cores_own_key() -> None:
    # One map for every panel control, keyed by core's override keys, not an
    # enum: the server checks them against core's capabilities (design 3.3).
    parameters = _parameters("dft_set")
    assert parameters["required"] == ["values"]
    assert parameters["properties"]["values"]["type"] == "object"
    assert "properties" not in parameters["properties"]["values"]
    assert parameters["additionalProperties"] is False


def test_set_is_the_only_tool_that_records_the_user_message() -> None:
    # design 3.3: relay traces back to what the user said. The runtime
    # injects the id; no tool takes it as a parameter.
    assert ORIGIN_AUDITED == {"dft_set"} <= CONTEXT_TOOLS
    for entry in TOOL_SCHEMA:
        assert "origin" not in str(entry["function"]["parameters"])


def test_settings_take_only_optional_narrowing() -> None:
    assert set(_parameters("dft_settings")["properties"]) == {"group"}
    assert "required" not in _parameters("dft_settings")


def test_the_only_ordering_tool_ranks_and_takes_no_parameters() -> None:
    # A spin-polarized review lists the candidates itself (#195); the chat
    # ranks them, behind a confirmation, on the open structure (#201).
    orderings = [name for name in TOOL_DISPATCH if "ordering" in name or "rank" in name]
    assert orderings == ["dft_rank_magnetic_orderings"]
    assert _parameters("dft_rank_magnetic_orderings")["properties"] == {}


# --- The tools on a chat's draft --------------------------------------------

STRUCTURE = _fixture("structure")
ATTACHED = HumanMessage(
    content=f"Set this up.\n\n[Attached file: {STRUCTURE['structure_name']}]\n"
    f"```cif\n{STRUCTURE['structure_content']}```"
)


class FakeCore:
    """goldilocks-core answering from its recorded responses; `answers`
    overrides a route ("POST /explain") with a function of the request."""

    def __init__(self, **answers: Callable[[dict], httpx.Response]) -> None:
        self.requests: list[tuple[str, dict | None]] = []
        self.answers = answers

    def __call__(self, request: httpx.Request) -> httpx.Response:
        route = f"{request.method} {request.url.path}"
        body = json.loads(request.content) if request.content else None
        self.requests.append((route, body))
        if route in self.answers:
            return self.answers[route](body)
        if route == "GET /capabilities":
            return httpx.Response(200, json=_fixture("capabilities"))
        if route == "POST /inspect":
            return httpx.Response(200, json=_fixture("inspect"))
        if route == "POST /explain":
            return httpx.Response(200, json=_fixture("explain"))
        if route == "POST /run":
            return httpx.Response(
                200, content=b"PK\x03\x04", headers={"content-type": "application/zip"}
            )
        return httpx.Response(
            404, json={"error": {"kind": "not_found", "message": route}}
        )

    def bodies(self, route: str) -> list[dict | None]:
        return [body for r, body in self.requests if r == route]


def _chat(tmp_path, monkeypatch, core: FakeCore, *, messages=(ATTACHED,)):
    """Runs `scenario(call, events)` in a chat: `call(tool, **args)` runs one
    tool with a fresh ToolContext; `events` collects what it sent."""
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "goldilocks.db")

    def run(scenario):
        async def main():
            events: list[dict] = []
            api = CoreApi(
                "http://core.test",
                transport=httpx.MockTransport(core),
                ensure_running=lambda: {"status": "ready"},
            )
            async with store.open_store() as db:

                async def call(tool: str, **args):
                    context = ToolContext("t1", list(messages), events.append, db, api)
                    return await TOOL_DISPATCH[tool](context, **args)

                result = await scenario(call, events, db)
            await api.aclose()
            return result

        return asyncio.run(main())

    return run


def _drafts(events: list[dict]) -> list[dict]:
    return [event["draft"] for event in events if event["type"] == "dft_draft"]


def test_open_structure_opens_the_chats_file_and_saves_the_draft(
    tmp_path, monkeypatch
) -> None:
    core = FakeCore()

    async def scenario(call, events, db):
        result = await call("dft_open_structure", file_name=STRUCTURE["structure_name"])
        return result, await store.get_dft_draft(db, "t1")

    result, saved = _chat(tmp_path, monkeypatch, core)(scenario)
    # Core inspected the chat's own file text, not anything the model typed.
    assert core.bodies("POST /inspect") == [{**STRUCTURE, "structure_format": "cif"}]
    assert result["structure"]["formula"] == _fixture("inspect")["structure"]["formula"]
    assert result["calculation"]["task"] == "scf_single_point"
    assert result["tasks_available"][0] == "scf_single_point"
    assert saved["revision"] == 1
    assert saved["structure"]["structure_name"] == STRUCTURE["structure_name"]


def test_open_structure_names_the_files_there_are(tmp_path, monkeypatch) -> None:
    async def scenario(call, events, db):
        with pytest.raises(ValueError, match="Structure files in this chat") as refused:
            await call("dft_open_structure", file_name="nope.cif")
        return str(refused.value), events

    message, events = _chat(tmp_path, monkeypatch, FakeCore())(scenario)
    assert STRUCTURE["structure_name"] in message
    assert _drafts(events) == []


def test_set_checks_with_core_then_commits_and_tells_the_browser(
    tmp_path, monkeypatch
) -> None:
    core = FakeCore()

    async def scenario(call, events, db):
        await call("dft_open_structure", file_name=STRUCTURE["structure_name"])
        result = await call("dft_set", values={"task": "phonon", "q_grid": [4, 4, 4]})
        return result, events, await store.get_dft_draft(db, "t1")

    result, events, saved = _chat(tmp_path, monkeypatch, core)(scenario)
    assert result["changed"] == {"task": "phonon", "q_grid": [4, 4, 4]}
    assert "records" in result
    last_explain = core.bodies("POST /explain")[-1]
    assert (last_explain["task"], last_explain["overrides"]) == (
        "phonon",
        {"q_grid": [4, 4, 4]},
    )
    assert (saved["revision"], saved["task"]) == (2, "phonon")
    assert _drafts(events)[-1] == saved


def test_set_commits_nothing_core_refuses(tmp_path, monkeypatch) -> None:
    refusal = {"error": {"kind": "invalid_request", "message": "no step reads q_grid"}}
    core = FakeCore()

    async def scenario(call, events, db):
        await call("dft_open_structure", file_name=STRUCTURE["structure_name"])
        core.answers["POST /explain"] = lambda body: httpx.Response(422, json=refusal)
        with pytest.raises(
            ValueError, match="Nothing was set, goldilocks-core refused it"
        ):
            await call("dft_set", values={"walltime_h": 24})
        return await store.get_dft_draft(db, "t1"), events

    saved, events = _chat(tmp_path, monkeypatch, core)(scenario)
    assert saved["revision"] == 1
    assert "walltime_h" not in saved["overrides"]
    assert len(_drafts(events)) == 1


def test_set_keeps_a_change_core_couldnt_review(tmp_path, monkeypatch) -> None:
    """Core failing on its side (500) says nothing about the draft: the
    change stays, as it did in the browser."""
    core = FakeCore()

    async def scenario(call, events, db):
        await call("dft_open_structure", file_name=STRUCTURE["structure_name"])
        core.answers["POST /explain"] = lambda body: httpx.Response(
            500, json={"error": {"kind": "internal_error", "message": "boom"}}
        )
        with pytest.raises(
            ValueError,
            match="The settings were changed, but goldilocks-core couldn't review them",
        ):
            await call("dft_set", values={"walltime_h": 24})
        return await store.get_dft_draft(db, "t1")

    saved = _chat(tmp_path, monkeypatch, core)(scenario)
    assert saved["overrides"]["walltime_h"] == 24


def test_set_before_a_structure_is_open_needs_no_core_review(
    tmp_path, monkeypatch
) -> None:
    core = FakeCore()

    async def scenario(call, events, db):
        result = await call("dft_set", values={"task": "band", "walltime_h": 12})
        opened = await call("dft_open_structure", file_name=STRUCTURE["structure_name"])
        return result, opened

    result, opened = _chat(tmp_path, monkeypatch, core)(scenario)
    assert result == {
        "changed": {"task": "band", "walltime_h": 12},
        "calculation": {
            "code": "quantum_espresso",
            "task": "band",
            "hpc": None,
            "overrides": {"walltime_h": 12},
        },
    }
    # The structure opens into the task and keeps the method setting.
    assert opened["calculation"]["task"] == "band"
    assert opened["calculation"]["overrides"] == {"walltime_h": 12}
    assert core.bodies("POST /explain") == []


def test_set_with_nothing_new_commits_nothing(tmp_path, monkeypatch) -> None:
    async def scenario(call, events, db):
        await call("dft_open_structure", file_name=STRUCTURE["structure_name"])
        await call("dft_set", values={"task": "scf_single_point"})
        return await store.get_dft_draft(db, "t1"), events

    saved, events = _chat(tmp_path, monkeypatch, FakeCore())(scenario)
    assert saved["revision"] == 1
    assert len(_drafts(events)) == 1


def test_a_draft_from_another_core_vocabulary_counts_as_none(
    tmp_path, monkeypatch
) -> None:
    """A draft saved under an older core (vocabulary 5, before 0.4.0
    renumbered afm-<n>) isn't reviewed with its old overrides: the tools
    treat it as no draft, as the embedded Workbench does, and opening the
    structure again starts a new one."""
    core = FakeCore()

    async def scenario(call, events, db):
        await call("dft_open_structure", file_name=STRUCTURE["structure_name"])
        row = await store.get_dft_draft(db, "t1")
        revision = row.pop("revision")
        stale = {
            **row,
            "vocabulary": "old",
            "overrides": {"magnetic_ordering": "afm-3"},
        }
        await store.put_dft_draft(db, "t1", stale, revision)
        with pytest.raises(ValueError, match="call dft_open_structure first"):
            await call("dft_review")
        await call("dft_open_structure", file_name=STRUCTURE["structure_name"])
        return await store.get_dft_draft(db, "t1")

    fresh = _chat(tmp_path, monkeypatch, core)(scenario)
    assert fresh["vocabulary"] == _fixture("capabilities")["vocabulary_version"]
    assert fresh["overrides"] == {}
    assert all(
        "magnetic_ordering" not in (body or {}).get("overrides", {})
        for body in core.bodies("POST /explain")
    )


def test_review_needs_an_open_structure(tmp_path, monkeypatch) -> None:
    async def scenario(call, events, db):
        with pytest.raises(ValueError, match="call dft_open_structure first"):
            await call("dft_review")
        await call("dft_open_structure", file_name=STRUCTURE["structure_name"])
        return await call("dft_review")

    review = _chat(tmp_path, monkeypatch, FakeCore())(scenario)
    assert set(review) == {"calculation", "records", "warnings", "blocking"}


def test_download_bundle_refuses_while_blocked_then_keeps_the_bundle(
    tmp_path, monkeypatch
) -> None:
    core = FakeCore()

    async def scenario(call, events, db):
        await call("dft_open_structure", file_name=STRUCTURE["structure_name"])
        core.answers["POST /explain"] = lambda body: httpx.Response(
            200, json=_fixture("explain-blocked")
        )
        with pytest.raises(ValueError, match="Input files can't be generated"):
            await call("dft_download_bundle")
        core.answers.pop("POST /explain")
        return await call("dft_download_bundle")

    result = _chat(tmp_path, monkeypatch, core)(scenario)
    stem = Path(STRUCTURE["structure_name"]).stem
    assert result["filename"] == f"{stem}-scf_single_point.zip"
    assert result["download_url"] == f"/api/chat/t1/dft/bundles/{result['filename']}"
    assert bundle_path("t1", result["filename"]).read_bytes() == b"PK\x03\x04"
    assert core.bodies("POST /run")[-1]["respond_with"] == "archive"


def _spin_polarized_explain() -> dict:
    """The recorded review, made spin-polarized and ferromagnetic by core's
    default, as core 0.4.0 reviews bcc Fe or NiO."""
    explain = _fixture("explain")
    magnetic = explain["records"]["magnetic"]
    ordering = {**magnetic["value"]["ordering"], "applied": "fm"}
    return {
        **explain,
        "records": {
            **explain["records"],
            "magnetic": {
                **magnetic,
                "value": {
                    **magnetic["value"],
                    "spin_polarized": True,
                    "ordering": ordering,
                },
                "field_sources": {
                    **magnetic["field_sources"],
                    "magnetic_ordering": "heuristic",
                },
            },
        },
    }


def _listing(*labels_and_atoms: tuple[str, int]) -> dict:
    """`POST /magnetic-orderings` as core 0.4.0 answers it: unranked."""
    return {
        "ranked": False,
        "candidates": [
            {
                "label": label,
                "formula": "Si",
                "natoms": natoms,
                "energy_per_atom_ev": None,
                "status": None,
                "is_recommended": False,
                "overrides": {"magnetic_ordering": label},
            }
            for label, natoms in labels_and_atoms
        ],
        "warnings": [],
    }


def test_a_spin_polarized_review_lists_the_magnetic_orderings(
    tmp_path, monkeypatch
) -> None:
    """#195: the chat shows the candidates without relying on the model to
    ask for them. A non-magnetic review costs no extra core call."""
    core = FakeCore(
        **{
            "POST /magnetic-orderings": lambda body: httpx.Response(
                200, json=_listing(("fm", 8), ("afm-1", 16))
            )
        }
    )

    async def scenario(call, events, db):
        await call("dft_open_structure", file_name=STRUCTURE["structure_name"])
        plain = await call("dft_review")
        assert core.bodies("POST /magnetic-orderings") == []
        core.answers["POST /explain"] = lambda body: httpx.Response(
            200, json=_spin_polarized_explain()
        )
        return (
            plain,
            await call("dft_review"),
            await call("dft_set", values={"walltime_h": 24}),
        )

    plain, review, changed = _chat(tmp_path, monkeypatch, core)(scenario)
    assert "magnetic_orderings" not in plain
    assert review["magnetic_orderings"] == {
        "applied": "fm",
        "source": "heuristic",
        "candidates": [
            {"label": "fm", "formula": "Si", "natoms": 8},
            {"label": "afm-1", "formula": "Si", "natoms": 16},
        ],
    }
    # dft_set returns the new review, orderings included.
    assert changed["magnetic_orderings"] == review["magnetic_orderings"]
    # The structure's own listing, of the chat's file.
    assert core.bodies("POST /magnetic-orderings")[0] == {
        **STRUCTURE,
        "structure_format": "cif",
    }


def test_a_listing_core_fails_leaves_the_review_with_the_reason(
    tmp_path, monkeypatch
) -> None:
    core = FakeCore(
        **{
            "POST /explain": lambda body: httpx.Response(
                200, json=_spin_polarized_explain()
            ),
            "POST /magnetic-orderings": lambda body: httpx.Response(
                500, json={"error": {"kind": "internal", "message": "spinforge"}}
            ),
        }
    )

    async def scenario(call, events, db):
        await call("dft_open_structure", file_name=STRUCTURE["structure_name"])
        return await call("dft_review")

    review = _chat(tmp_path, monkeypatch, core)(scenario)
    assert review["records"]["magnetic"]["value"]["spin_polarized"] is True
    orderings = review["magnetic_orderings"]
    assert orderings["applied"] == "fm"
    assert "candidates" not in orderings
    assert "internal: spinforge" in orderings["error"]


def _ranking_core(*statuses: dict, **answers) -> FakeCore:
    """A core whose spin-polarized review gets ranked: the job is queued,
    then answers `statuses` in turn, the last one for good."""
    queue = list(statuses)

    def status(body):
        return httpx.Response(200, json=queue.pop(0) if len(queue) > 1 else queue[0])

    return FakeCore(
        **{
            "POST /explain": lambda body: httpx.Response(
                200, json=_spin_polarized_explain()
            ),
            "POST /magnetic-orderings/rank": lambda body: httpx.Response(
                202, json={"job_id": "j1", "state": "queued", "position": 1}
            ),
            "GET /magnetic-orderings/rank/j1": status,
            "DELETE /magnetic-orderings/rank/j1": lambda body: httpx.Response(204),
            **answers,
        }
    )


# NiO as core 0.4.0 ranks it (2026-12-04, staging): afm-1 lowest.
NIO_REPORT = {
    "ranked": True,
    "candidates": [
        {
            "label": "fm",
            "formula": "NiO",
            "natoms": 2,
            "energy_per_atom_ev": -5.944782848796798,
            "status": "ok",
            "is_recommended": False,
            "overrides": {"magnetic_ordering": "fm"},
        },
        {
            "label": "afm-1",
            "formula": "NiO",
            "natoms": 4,
            "energy_per_atom_ev": -5.954883023288505,
            "status": "ok",
            "is_recommended": True,
            "overrides": {"magnetic_ordering": "afm-1"},
        },
        {
            "label": "afm-2",
            "formula": "NiO",
            "natoms": 4,
            "energy_per_atom_ev": -5.954148787870595,
            "status": "ok",
            "is_recommended": False,
            "overrides": {"magnetic_ordering": "afm-2"},
        },
    ],
    "warnings": [],
}


def test_the_ranking_runs_cores_job_to_the_end_and_shows_its_progress(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(ranking, "POLL_SECONDS", 0)
    core = _ranking_core(
        {"job_id": "j1", "state": "running", "progress": None},
        {"job_id": "j1", "state": "running", "progress": {"done": 1, "total": 3}},
        {"job_id": "j1", "state": "done", "report": NIO_REPORT},
    )

    async def scenario(call, events, db):
        await call("dft_open_structure", file_name=STRUCTURE["structure_name"])
        return await call("dft_rank_magnetic_orderings"), events

    result, events = _chat(tmp_path, monkeypatch, core)(scenario)
    assert result["applied"] == "fm"
    # Lowest energy first, each with how far above the lowest it is.
    assert [
        (c["label"], c["relative_mev_per_atom"], c["is_recommended"])
        for c in result["candidates"]
    ] == [("afm-1", 0.0, True), ("afm-2", 0.7, False), ("fm", 10.1, False)]
    assert result["candidates"][0]["energy_per_atom_ev"] == -5.954883023288505
    # The candidates' override values stay with core and the panel.
    assert "overrides" not in json.dumps(result)
    # The structure ranked is the chat's own file.
    assert core.bodies("POST /magnetic-orderings/rank") == [
        {**STRUCTURE, "structure_format": "cif"}
    ]
    labels = [e["label"] for e in events if e["type"] == "tool_status"]
    assert labels[-3:] == [
        "mMACE ranking: queued, 1 ranking ahead",
        "mMACE ranking: listing the candidates...",
        "mMACE ranking: candidate 2 of 3...",
    ]


def test_the_ranking_needs_a_spin_polarized_calculation(tmp_path, monkeypatch) -> None:
    core = _ranking_core(
        {"job_id": "j1", "state": "done", "report": NIO_REPORT},
        **{"POST /explain": lambda body: httpx.Response(200, json=_fixture("explain"))},
    )

    async def scenario(call, events, db):
        await call("dft_open_structure", file_name=STRUCTURE["structure_name"])
        with pytest.raises(ValueError, match="isn't spin-polarized"):
            await call("dft_rank_magnetic_orderings")

    _chat(tmp_path, monkeypatch, core)(scenario)
    assert core.bodies("POST /magnetic-orderings/rank") == []


def test_a_ranking_core_fails_is_the_tools_error(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(ranking, "POLL_SECONDS", 0)
    core = _ranking_core(
        {
            "job_id": "j1",
            "state": "failed",
            "error": {"kind": "ranking_failed", "message": "mMACE ran out of memory"},
        }
    )

    async def scenario(call, events, db):
        await call("dft_open_structure", file_name=STRUCTURE["structure_name"])
        with pytest.raises(ValueError, match="failed: mMACE ran out of memory"):
            await call("dft_rank_magnetic_orderings")

    _chat(tmp_path, monkeypatch, core)(scenario)


def test_stopping_a_ranking_cancels_cores_job(tmp_path, monkeypatch) -> None:
    """The user's Stop cancels the chat's request, and with it the tool: the
    job goes too, rather than holding the GPU queue until core drops it."""
    monkeypatch.setattr(ranking, "POLL_SECONDS", 0.01)
    core = _ranking_core({"job_id": "j1", "state": "running", "progress": None})

    async def scenario(call, events, db):
        await call("dft_open_structure", file_name=STRUCTURE["structure_name"])
        running = asyncio.create_task(call("dft_rank_magnetic_orderings"))
        while not core.bodies("GET /magnetic-orderings/rank/j1"):
            await asyncio.sleep(0.01)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running

    _chat(tmp_path, monkeypatch, core)(scenario)
    assert core.bodies("DELETE /magnetic-orderings/rank/j1") == [None]


def test_a_ranking_past_the_time_limit_is_cancelled(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(ranking, "POLL_SECONDS", 0)
    monkeypatch.setattr(ranking, "TIME_LIMIT_SECONDS", 0)
    core = _ranking_core({"job_id": "j1", "state": "running", "progress": None})

    async def scenario(call, events, db):
        await call("dft_open_structure", file_name=STRUCTURE["structure_name"])
        with pytest.raises(ValueError, match="took longer than"):
            await call("dft_rank_magnetic_orderings")

    _chat(tmp_path, monkeypatch, core)(scenario)
    assert core.bodies("DELETE /magnetic-orderings/rank/j1") == [None]


def test_a_structure_core_refuses_leaves_the_draft_as_it_was(
    tmp_path, monkeypatch
) -> None:
    """The structure is inspected before anything is committed: one core
    can't read is the tool's error, and the open one stays open."""
    broken = HumanMessage(
        content="[Attached file: broken.cif]\n```cif\ndata_broken\n```"
    )
    core = FakeCore()

    async def scenario(call, events, db):
        await call("dft_open_structure", file_name=STRUCTURE["structure_name"])
        core.answers["POST /inspect"] = lambda body: httpx.Response(
            422, json={"error": {"kind": "invalid_structure", "message": "no atoms"}}
        )
        with pytest.raises(ValueError, match="invalid_structure: no atoms"):
            await call("dft_open_structure", file_name="broken.cif")
        return await store.get_dft_draft(db, "t1"), events

    saved, events = _chat(tmp_path, monkeypatch, core, messages=(ATTACHED, broken))(
        scenario
    )
    assert saved["structure"]["structure_name"] == STRUCTURE["structure_name"]
    assert len(_drafts(events)) == 1
