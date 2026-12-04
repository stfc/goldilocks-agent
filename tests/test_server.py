"""HTTP layer for projects/conversations (design doc 16.5) and the chat bridge.

Uses `GOLDILOCKS_AGENT_MODEL=not-a-real-provider/nope` so chat requests fail
fast inside litellm with no network call (see graph.resolve_model) --
these tests are about the HTTP contract and indexing side effects, not
about getting a real model reply (that's test_graph.py's job).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from goldilocks_agent.core_api import CoreApi

FIXTURES = Path(__file__).resolve().parents[1] / "app" / "src" / "__fixtures__" / "core"


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())


def _recorded_core(request: httpx.Request) -> httpx.Response:
    """goldilocks-core answering from its recorded responses, so no test
    reaches a real core."""
    route = f"{request.method} {request.url.path}"
    answers = {
        "GET /capabilities": "capabilities",
        "POST /inspect": "inspect",
        "POST /explain": "explain",
    }
    if route in answers:
        return httpx.Response(200, json=_fixture(answers[route]))
    if route == "POST /run":
        return httpx.Response(
            200, content=b"PK\x03\x04", headers={"content-type": "application/zip"}
        )
    return httpx.Response(404, json={"error": {"kind": "not_found", "message": route}})


def _make_client(tmp_path, monkeypatch, core=_recorded_core):
    monkeypatch.setenv("GOLDILOCKS_AGENT_MODEL", "not-a-real-provider/nope")
    monkeypatch.setattr("goldilocks_agent.store.DB_PATH", tmp_path / "goldilocks.db")
    monkeypatch.setattr(
        "goldilocks_agent.server.CoreApi",
        lambda: CoreApi(
            "http://core.test",
            transport=httpx.MockTransport(core),
            ensure_running=lambda: {"status": "ready"},
        ),
    )
    # No test installs the real MLIP Playground environment at startup.
    monkeypatch.setattr(
        "goldilocks_agent.tools.mlip_playground.environment.start_install",
        lambda on_ready=None: None,
    )
    from goldilocks_agent.server import app

    return TestClient(app)


def _stub_litellm(
    monkeypatch,
    tool: str = "dft_review",
    arguments: str = "{}",
    batch: list[tuple[str, str]] | None = None,
) -> list[dict]:
    """Replaces `litellm.acompletion` with a stream that calls `tool` (or
    every `(name, arguments)` in `batch`, in one turn) on the first call and
    replies "Reviewed." after that. Returns the list of calls it gets, each
    as its `model`, `messages` and `tools` arguments."""
    calls: list[dict] = []
    first_turn = batch or [(tool, arguments)]

    def chunk(content=None, tool_calls=None):
        delta = SimpleNamespace(content=content, tool_calls=tool_calls)
        return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])

    async def acompletion(*, model, messages, tools, **_):
        calls.append({"model": model, "messages": messages, "tools": tools})
        if len(calls) == 1:
            chunks = [
                chunk(
                    tool_calls=[
                        SimpleNamespace(
                            index=i,
                            id=f"call-{i + 1}",
                            function=SimpleNamespace(name=name, arguments=args),
                        )
                    ]
                )
                for i, (name, args) in enumerate(first_turn)
            ]
        else:
            chunks = [chunk(content="Reviewed.")]

        async def stream():
            for c in chunks:
                yield c

        return stream()

    monkeypatch.setattr("goldilocks_agent.graph.litellm.acompletion", acompletion)
    monkeypatch.setattr("goldilocks_agent.graph.get_api_key", lambda provider: "k")
    return calls


def _tool_turn(client, model_id: str, **fields) -> None:
    """Sends a turn that calls `dft_review`, which runs on the server, then
    gets the model's reply: two model calls, with `model_id` and any other
    request `fields` -- what the browser sends."""
    reply = client.post(
        "/api/chat",
        json={
            "thread_id": "t",
            "message": {"role": "user", "content": "Review it."},
            "model_id": model_id,
            **fields,
        },
    )
    assert "Reviewed." in reply.text


def _system_prompts(calls: list[dict]) -> list[str]:
    """The system message content of each model call, which must come first."""
    for call in calls:
        assert call["messages"][0]["role"] == "system"
        assert all(m["role"] != "system" for m in call["messages"][1:])
    return [call["messages"][0]["content"] for call in calls]


def _events(stream: str) -> list[tuple[str, dict | str]]:
    """The SSE frames of one /api/chat response, as (event, data) pairs;
    untyped text deltas come back as ("text", ...)."""
    frames = []
    for block in stream.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if lines.get("data") in (None, "[DONE]"):
            continue
        frames.append((lines.get("event", "text"), json.loads(lines["data"])))
    return frames


def test_each_tool_call_gets_its_status_when_it_starts(tmp_path, monkeypatch) -> None:
    """#19: one turn calling several tools shows one status line per call,
    each right before that call runs (not the whole batch up front, which
    left "Calling dft_review..." on screen while the structure was still
    opening). Each tool runs once (c7bfc57's duplicate-execution fix), and
    opening a structure tells the browser of the chat's new draft (#142)."""
    runs = []

    async def find_in_databases(**kwargs):
        runs.append(kwargs)
        return {"groups": []}

    from goldilocks_agent.tools import TOOL_DISPATCH

    monkeypatch.setitem(TOOL_DISPATCH, "find_in_databases", find_in_databases)
    structure = _fixture("structure")
    attached = (
        f"[Attached file: {structure['structure_name']}]\n"
        f"```cif\n{structure['structure_content']}```"
    )
    with _make_client(tmp_path, monkeypatch) as client:
        _stub_litellm(
            monkeypatch,
            batch=[
                ("find_in_databases", '{"formula": "Si"}'),
                (
                    "dft_open_structure",
                    json.dumps({"file_name": structure["structure_name"]}),
                ),
                ("dft_review", "{}"),
            ],
        )
        message = {
            "role": "user",
            "content": f"Find Si, open it and review it.\n\n{attached}",
        }
        frames = _events(
            client.post("/api/chat", json={"thread_id": "t", "message": message}).text
        )

    shape = [(event, data.get("tool")) for event, data in frames if event != "text"]
    assert shape == [
        ("tool_status", "find_in_databases"),
        ("tool_result", "find_in_databases"),
        ("tool_status", "dft_open_structure"),
        ("dft_draft", None),
        ("tool_result", "dft_open_structure"),
        ("tool_status", "dft_review"),
        ("tool_result", "dft_review"),
    ]
    review = next(
        data
        for event, data in frames
        if event == "tool_result" and data["tool"] == "dft_review"
    )
    assert "records" in review["result"]
    assert ("text", "Reviewed.") in frames
    assert runs == [{"formula": "Si"}]


def _ranking_core(ranked: list[str]):
    """The recorded core, reviewing a spin-polarized calculation and ranking
    its orderings at once; each ranking it is asked for goes to `ranked`."""

    def core(request: httpx.Request) -> httpx.Response:
        route = f"{request.method} {request.url.path}"
        if route == "POST /explain":
            explain = _fixture("explain")
            explain["records"]["magnetic"]["value"]["spin_polarized"] = True
            return httpx.Response(200, json=explain)
        if route == "POST /magnetic-orderings/rank":
            ranked.append(route)
            return httpx.Response(202, json={"job_id": "j1", "state": "running"})
        if route == "GET /magnetic-orderings/rank/j1":
            report = {
                "ranked": True,
                "candidates": [
                    {"label": "fm", "natoms": 8, "energy_per_atom_ev": -5.0},
                    {"label": "afm-1", "natoms": 8, "energy_per_atom_ev": -5.01},
                ],
                "warnings": [],
            }
            return httpx.Response(200, json={"state": "done", "report": report})
        return _recorded_core(request)

    return core


@pytest.mark.parametrize("approved", [False, True])
def test_the_chat_ranks_magnetic_orderings_only_once_the_user_approves(
    tmp_path, monkeypatch, approved
) -> None:
    """#201: the ranking waits behind a confirmation card. Declined, core is
    never asked to rank; approved, it ranks, and the browser gets the
    result for the chat's card."""
    from goldilocks_agent.tools.dft_workbench import ranking

    monkeypatch.setattr(ranking, "POLL_SECONDS", 0)
    structure = _fixture("structure")
    attached = (
        f"[Attached file: {structure['structure_name']}]\n"
        f"```cif\n{structure['structure_content']}```"
    )
    ranked: list[str] = []
    with _make_client(tmp_path, monkeypatch, core=_ranking_core(ranked)) as client:
        _stub_litellm(
            monkeypatch,
            batch=[
                (
                    "dft_open_structure",
                    json.dumps({"file_name": structure["structure_name"]}),
                ),
                ("dft_rank_magnetic_orderings", "{}"),
            ],
        )
        message = {"role": "user", "content": f"Rank the orderings.\n\n{attached}"}
        first = _events(
            client.post("/api/chat", json={"thread_id": "t", "message": message}).text
        )
        card = next(data for event, data in first if event == "confirmation_needed")
        assert card["tool"] == "dft_rank_magnetic_orderings"
        assert "mMACE" in card["label"]
        assert ranked == []
        resumed = _events(
            client.post(
                "/api/chat",
                json={"thread_id": "t", "resume": {"approved": approved}},
            ).text
        )

    result = next(
        data["result"]
        for event, data in resumed
        if event == "tool_result" and data["tool"] == "dft_rank_magnetic_orderings"
    )
    if approved:
        assert ranked == ["POST /magnetic-orderings/rank"]
        assert [c["label"] for c in result["candidates"]] == ["afm-1", "fm"]
    else:
        assert ranked == []
        assert "declined" in result["error"]
    assert ("text", "Reviewed.") in resumed


def test_local_build_resume_runs_on_the_selected_model(tmp_path, monkeypatch) -> None:
    """#14: a local build has no model override, so a resume after a
    confirmation card runs on the `model_id` it carries, not the local
    fallback."""
    arguments = json.dumps({"structure_content": "data_x", "structure_name": "x.cif"})
    with _make_client(tmp_path, monkeypatch) as client:
        monkeypatch.delenv("GOLDILOCKS_AGENT_MODEL")
        calls = _stub_litellm(
            monkeypatch, tool="run_mlip_singlepoint", arguments=arguments
        )
        first = client.post(
            "/api/chat",
            json={
                "thread_id": "t",
                "message": {"role": "user", "content": "Run a single point."},
                "model_id": "anthropic-claude",
            },
        )
        assert "event: confirmation_needed" in first.text
        resumed = client.post(
            "/api/chat",
            json={
                "thread_id": "t",
                "resume": {"approved": False},
                "model_id": "anthropic-claude",
            },
        )
        assert "Reviewed." in resumed.text
    assert [c["model"] for c in calls] == [
        "anthropic/claude-sonnet-5",
        "anthropic/claude-sonnet-5",
    ]


def test_web_build_stays_on_the_pinned_model(tmp_path, monkeypatch) -> None:
    """The shared web build answers with its pinned local model only
    (`GOLDILOCKS_AGENT_MODEL` in deploy/stfc-cloud/docker-compose.yml),
    whatever `model_id` a request names -- every call of a turn included."""
    monkeypatch.setenv("GOLDILOCKS_AGENT_SHARED_DEPLOYMENT", "1")
    with _make_client(tmp_path, monkeypatch) as client:
        monkeypatch.setenv("GOLDILOCKS_AGENT_MODEL", "ollama_chat/qwen3.8:27b")
        calls = _stub_litellm(monkeypatch)
        _tool_turn(client, "anthropic-claude")
    assert [c["model"] for c in calls] == [
        "ollama_chat/qwen3.8:27b",
        "ollama_chat/qwen3.8:27b",
    ]


def test_every_model_call_starts_with_the_system_prompt_and_never_stores_it(
    tmp_path, monkeypatch
) -> None:
    """#72: the system prompt goes first on every call, the resume after a
    client tool call included, and never into the checkpointer -- a
    reworded prompt reaches old chats too."""
    from goldilocks_agent.agent_profile import LOCAL
    from goldilocks_agent.graph import system_message

    monkeypatch.setattr("goldilocks_agent.server.read_experience_level", lambda: None)
    with _make_client(tmp_path, monkeypatch) as client:
        calls = _stub_litellm(monkeypatch)
        _tool_turn(client, "local")
        history = client.get("/api/chat/t").json()["messages"]
    assert _system_prompts(calls) == [system_message(LOCAL, None)["content"]] * 2
    assert [m["role"] for m in history] == ["user", "assistant", "tool", "assistant"]


def test_local_build_pitches_the_prompt_at_the_saved_experience_level(
    tmp_path, monkeypatch
) -> None:
    """A local build reads its own saved preference (design doc 12.2), not
    a level a request names."""
    from goldilocks_agent.agent_profile import LOCAL
    from goldilocks_agent.graph import system_message

    monkeypatch.setattr("goldilocks_agent.server.read_experience_level", lambda: "new")
    with _make_client(tmp_path, monkeypatch) as client:
        calls = _stub_litellm(monkeypatch)
        _tool_turn(client, "local", experience_level="advanced")
    assert _system_prompts(calls) == [system_message(LOCAL, "new")["content"]] * 2


def test_web_build_pitches_the_prompt_at_the_level_the_tab_sends(
    tmp_path, monkeypatch
) -> None:
    """The shared deployment has no per-user place to keep the setting, so
    each tab sends its own (§19.2); the one server-side file is never read
    there, and its routes are refused."""
    from goldilocks_agent.agent_profile import WEB
    from goldilocks_agent.graph import system_message

    monkeypatch.setenv("GOLDILOCKS_AGENT_SHARED_DEPLOYMENT", "1")
    monkeypatch.setattr("goldilocks_agent.server.read_experience_level", lambda: "new")
    with _make_client(tmp_path, monkeypatch) as client:
        calls = _stub_litellm(monkeypatch)
        _tool_turn(client, "local", experience_level="advanced")
        assert client.get("/api/preferences").status_code == 404
        saved = client.post("/api/preferences", json={"experience_level": "new"})
        assert saved.status_code == 404
    assert _system_prompts(calls) == [system_message(WEB, "advanced")["content"]] * 2


def test_chat_rejects_an_unknown_experience_level(tmp_path, monkeypatch) -> None:
    with _make_client(tmp_path, monkeypatch) as client:
        response = client.post(
            "/api/chat",
            json={
                "thread_id": "t",
                "message": {"role": "user", "content": "Hi"},
                "experience_level": "expert",
            },
        )
    assert response.status_code == 422


def test_read_shared_deployment_enabled_env_var(monkeypatch) -> None:
    from goldilocks_agent.config import read_shared_deployment_enabled

    monkeypatch.delenv("GOLDILOCKS_AGENT_SHARED_DEPLOYMENT", raising=False)
    assert read_shared_deployment_enabled() is False
    monkeypatch.setenv("GOLDILOCKS_AGENT_SHARED_DEPLOYMENT", "1")
    assert read_shared_deployment_enabled() is True
    monkeypatch.setenv("GOLDILOCKS_AGENT_SHARED_DEPLOYMENT", "0")
    assert read_shared_deployment_enabled() is False


def test_shared_deployment_blocks_projects_and_conversations_routes(
    tmp_path, monkeypatch
) -> None:
    """Design doc §19.2: `projects`/`conversations` have no per-user column
    and never will -- on a shared server, listing "all rows" means listing
    everyone's history. This has to be refused at the route, not just left
    unused by the shared-mode frontend build."""
    monkeypatch.setenv("GOLDILOCKS_AGENT_SHARED_DEPLOYMENT", "1")
    with _make_client(tmp_path, monkeypatch) as client:
        assert client.get("/api/projects").status_code == 404
        create_response = client.post(
            "/api/projects", json={"name": "x", "color": "#fff"}
        )
        assert create_response.status_code == 404
        assert client.delete("/api/projects/some-id").status_code == 404
        assert client.get("/api/conversations").status_code == 404
        assert (
            client.patch(
                "/api/conversations/some-id", json={"project_id": None}
            ).status_code
            == 404
        )
        assert client.delete("/api/conversations/some-id").status_code == 404


def test_shared_deployment_blocks_credentials_routes(tmp_path, monkeypatch) -> None:
    """`~/.config/goldilocks/config.toml` is one file on the server, not a
    per-thread/per-user store -- letting any visitor write to it on a shared
    server would mean the first person who opens Settings sets everyone
    else's provider key (their own account gets billed for the whole
    instance's traffic, silently). Refused at the route, not just left
    unused by the shared-mode frontend build."""
    monkeypatch.setenv("GOLDILOCKS_AGENT_SHARED_DEPLOYMENT", "1")
    with _make_client(tmp_path, monkeypatch) as client:
        assert client.get("/api/credentials").status_code == 404
        save_response = client.post(
            "/api/credentials", json={"provider": "anthropic", "api_key": "sk-test"}
        )
        assert save_response.status_code == 404


def test_shared_deployment_skips_conversation_indexing(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("GOLDILOCKS_AGENT_SHARED_DEPLOYMENT", "1")
    calls = []

    async def fake_touch_conversation(*args, **kwargs):
        calls.append((args, kwargs))

    monkeypatch.setattr(
        "goldilocks_agent.server.store.touch_conversation", fake_touch_conversation
    )
    with _make_client(tmp_path, monkeypatch) as client:
        response = client.post(
            "/api/chat",
            json={
                "thread_id": "thread-1",
                "message": {"role": "user", "content": "Hello"},
            },
        )
        assert response.status_code == 200
    assert calls == []


def test_chat_concurrency_limit_returns_429_when_saturated(
    tmp_path, monkeypatch
) -> None:
    """Design doc §19.7: the real safe number needs measuring on the target
    VM, not guessing -- this only tests the mechanism (fail fast, don't
    queue), with the limit set to an arbitrary 1 for determinism."""
    monkeypatch.setenv("GOLDILOCKS_AGENT_CHAT_CONCURRENCY_LIMIT", "1")
    with _make_client(tmp_path, monkeypatch) as client:
        import goldilocks_agent.server as server_module

        monkeypatch.setattr(server_module, "_active_chat_requests", 1)
        response = client.post(
            "/api/chat",
            json={
                "thread_id": "thread-1",
                "message": {"role": "user", "content": "Hello"},
            },
        )
        assert response.status_code == 429


def test_chat_concurrency_limit_unset_by_default(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("GOLDILOCKS_AGENT_CHAT_CONCURRENCY_LIMIT", raising=False)
    with _make_client(tmp_path, monkeypatch) as client:
        import goldilocks_agent.server as server_module

        monkeypatch.setattr(server_module, "_active_chat_requests", 10_000)
        response = client.post(
            "/api/chat",
            json={
                "thread_id": "thread-1",
                "message": {"role": "user", "content": "Hello"},
            },
        )
        assert response.status_code == 200


def test_project_crud_round_trip(tmp_path, monkeypatch) -> None:
    with _make_client(tmp_path, monkeypatch) as client:
        created = client.post(
            "/api/projects", json={"name": "Perovskites", "color": "#3b82f6"}
        ).json()
        assert created["name"] == "Perovskites"

        listed = client.get("/api/projects").json()
        assert [p["id"] for p in listed] == [created["id"]]

        client.delete(f"/api/projects/{created['id']}")
        assert client.get("/api/projects").json() == []


def test_chat_indexes_conversation_even_when_model_call_fails(
    tmp_path, monkeypatch
) -> None:
    with _make_client(tmp_path, monkeypatch) as client:
        project = client.post(
            "/api/projects", json={"name": "Perovskites", "color": "#3b82f6"}
        ).json()

        response = client.post(
            "/api/chat",
            json={
                "thread_id": "thread-1",
                "message": {"role": "user", "content": "Hello"},
                "title": "Hello",
                "project_id": project["id"],
            },
        )
        assert response.status_code == 200
        # the model error surfaced in the stream, not swallowed
        assert "not-a-real-provider" in response.text

        conversations = client.get("/api/conversations").json()
        assert len(conversations) == 1
        assert conversations[0]["id"] == "thread-1"
        assert conversations[0]["project_id"] == project["id"]
        assert conversations[0]["title"] == "Hello"


def test_conversation_search_matches_titles_and_written_text_only(
    tmp_path, monkeypatch
) -> None:
    """The local sidebar search finds a chat by its title or by what the user
    or the assistant wrote, ignoring case, but not by a tool result or an
    attached file's contents: those hold structure files and JSON that would
    match nearly any query. A message's bubble text names its attachment."""

    async def find_in_databases(**kwargs):
        return {"groups": [{"formula": "Perovskite-in-a-tool-result"}]}

    from goldilocks_agent.tools import TOOL_DISPATCH

    monkeypatch.setitem(TOOL_DISPATCH, "find_in_databases", find_in_databases)
    with _make_client(tmp_path, monkeypatch) as client:
        _stub_litellm(monkeypatch, tool="find_in_databases", arguments="{}")
        client.post(
            "/api/chat",
            json={
                "thread_id": "silicon",
                "message": {"role": "user", "content": "Find bulk SILICON for me"},
                "title": "Database lookup",
            },
        )
        _stub_litellm(monkeypatch, tool="find_in_databases", arguments="{}")
        client.post(
            "/api/chat",
            json={
                "thread_id": "iron",
                "message": {
                    "role": "user",
                    "content": "Find bcc iron\n\n[Attached file: frame.cif]\n"
                    "```cif\ndata_zeolite\n```",
                    "display": "Find bcc iron · 📎 frame.cif",
                },
                "title": "Magnetic Fe",
            },
        )

        def search(q):
            response = client.get("/api/conversations/search", params={"q": q})
            assert response.status_code == 200
            return sorted(response.json())

        assert search("silicon") == ["silicon"]
        assert search("magnetic fe") == ["iron"]
        assert search("reviewed") == ["iron", "silicon"]
        assert search("perovskite") == []
        assert search("frame.cif") == ["iron"]
        assert search("zeolite") == []
        assert search("   ") == []


def test_a_messages_display_comes_back_on_reload_but_never_reaches_the_model(
    tmp_path, monkeypatch
) -> None:
    """The bubble text a message is sent with (an attached file's name, not
    its contents) is kept with it, so a reloaded chat shows it; the model
    only ever gets the content."""

    async def find_in_databases(**kwargs):
        return {"groups": []}

    from goldilocks_agent.tools import TOOL_DISPATCH

    monkeypatch.setitem(TOOL_DISPATCH, "find_in_databases", find_in_databases)
    content = "Find this.\n\n[Attached file: Si.cif]\n```cif\ndata_Si\n```"
    with _make_client(tmp_path, monkeypatch) as client:
        calls = _stub_litellm(monkeypatch, tool="find_in_databases")
        client.post(
            "/api/chat",
            json={
                "thread_id": "t",
                "message": {
                    "role": "user",
                    "content": content,
                    "display": "Find this. · 📎 Si.cif",
                },
            },
        )
        history = client.get("/api/chat/t").json()["messages"]

    assert history[0] == {
        "role": "user",
        "content": content,
        "display": "Find this. · 📎 Si.cif",
    }
    assert all("display" not in entry for entry in history[1:])
    sent = [m for call in calls for m in call["messages"] if m["role"] == "user"]
    assert sent == [{"role": "user", "content": content}] * len(calls)


_PANEL_DRAFT = {
    "vocabulary": "6",
    "structure": {"structure_content": "data_Si\n", "structure_name": "Si.cif"},
    "code": "quantum_espresso",
    "task": "scf_single_point",
    "hpc": None,
    "overrides": {},
}


def _panel_saves(client, base_revision: int, **fields) -> None:
    """The DFT Workbench panel saving the chat's draft, as the browser does."""
    reply = client.put(
        "/api/chat/t/dft/draft",
        json={"base_revision": base_revision, "draft": {**_PANEL_DRAFT, **fields}},
    )
    assert reply.status_code == 200


def _say(client, text: str) -> list[tuple[str, dict | str]]:
    reply = client.post(
        "/api/chat",
        json={"thread_id": "t", "message": {"role": "user", "content": text}},
    )
    return _events(reply.text)


def _last_user_message(call: dict) -> str:
    return [m for m in call["messages"] if m["role"] == "user"][-1]["content"]


def test_a_panel_change_between_turns_reaches_the_model_once_as_a_note(
    tmp_path, monkeypatch
) -> None:
    """#196: what the user changed in DFT Workbench's panel since the
    model's last turn goes ahead of their next message, once, and the chat
    gets it to show on that message, live and after a reload."""
    from goldilocks_agent.tools.note import HEADER

    with _make_client(tmp_path, monkeypatch) as client:
        calls = _stub_litellm(monkeypatch)  # reviews, then replies
        _panel_saves(client, 0)
        _say(client, "Review it.")
        _panel_saves(client, 1, task="band")
        events = _say(client, "What is set now?")
        _say(client, "Thanks.")
        history = client.get("/api/chat/t").json()["messages"]

    first, _, changed, unchanged = (_last_user_message(call) for call in calls)
    assert first.startswith(f"{HEADER}\nDFT Workbench:\n- opened Si.cif\n")
    note = f"{HEADER}\nDFT Workbench:\n- task: scf_single_point → band"
    assert changed == f"{note}\n\nWhat is set now?"
    assert unchanged == "Thanks."
    assert events[0] == ("tools_note", {"type": "tools_note", "note": note})
    users = [entry for entry in history if entry["role"] == "user"]
    assert users[1] == {
        "role": "user",
        "content": changed,
        "display": "What is set now?",
        "tools_note": note,
    }
    assert users[2] == {"role": "user", "content": "Thanks."}


def test_a_change_a_chat_tool_made_isnt_noted_again(tmp_path, monkeypatch) -> None:
    """#196: the model saw the draft its own dft_set saved in the tool's
    result, so the next turn carries no note of it."""
    with _make_client(tmp_path, monkeypatch) as client:
        calls = _stub_litellm(
            monkeypatch, tool="dft_set", arguments='{"values": {"task": "band"}}'
        )
        _panel_saves(client, 0)
        _say(client, "Switch it to a band structure.")
        draft = client.get("/api/chat/t/dft/draft").json()["draft"]
        events = _say(client, "What is set now?")

    assert (draft["revision"], draft["task"]) == (2, "band")
    assert _last_user_message(calls[-1]) == "What is set now?"
    assert all(event != "tools_note" for event, _ in events)


def test_what_the_panels_did_reaches_the_model_once_in_the_next_note(
    tmp_path, monkeypatch
) -> None:
    """#196 phase 2: an MLIP run, a database search, a download and an mMACE
    ranking the user made in the panels for a chat go in the model's next
    note, once. A run for no chat, or a ranking still running, adds
    nothing; a ranking polled again after it is done is noted once."""
    from goldilocks_agent import core_server
    from goldilocks_agent.tools import TOOL_DISPATCH
    from goldilocks_agent.tools.mlip_playground.models import GeomOptResult
    from goldilocks_agent.tools.note import HEADER
    from goldilocks_agent.tools.structure_search.models import (
        CandidateGroup,
        GroupedSearchResult,
    )

    async def geomopt(*args):
        return GeomOptResult(final_energy=-43.2, max_force=0.01)

    async def search(formula, properties):
        group = CandidateGroup(
            formula="NaCl",
            spacegroup="Fm-3m",
            sources=["Materials Cloud", "JARVIS"],
            entries=[],
        )
        return GroupedSearchResult(
            query_formula=formula,
            groups=[group],
            ungrouped=[],
            truncated_group_count=0,
            errors={"NOMAD": "timed out"},
        )

    async def find_in_databases(**kwargs):
        return {"groups": []}

    states = iter(["running", "done", "done"])
    report = {
        "candidates": [
            {"label": "fm", "energy_per_atom_ev": -5.9448, "is_recommended": False},
            {"label": "afm-1", "energy_per_atom_ev": -5.9549, "is_recommended": True},
        ]
    }
    forwarded: list[dict] = []
    real_request = httpx.AsyncClient.request

    async def core(self, method, url, **kwargs):
        if not str(url).startswith(core_server.CORE_SERVER_BASE_URL):
            return await real_request(self, method, url, **kwargs)
        forwarded.append(kwargs["headers"])
        return httpx.Response(200, json={"state": next(states), "report": report})

    monkeypatch.setattr(httpx.AsyncClient, "request", core)
    monkeypatch.setattr(
        "goldilocks_agent.server.mlip_playground.run_geometry_optimization", geomopt
    )
    monkeypatch.setattr(
        "goldilocks_agent.server.mlip_playground.run_singlepoint", geomopt
    )
    monkeypatch.setattr(
        "goldilocks_agent.server.structure_search.find_in_databases", search
    )
    monkeypatch.setitem(TOOL_DISPATCH, "find_in_databases", find_in_databases)
    run = {"structure_content": "data_Si", "structure_name": "Si.cif"}
    with _make_client(tmp_path, monkeypatch) as client:
        calls = _stub_litellm(monkeypatch, tool="find_in_databases")
        client.post(
            "/api/mlip/geomopt",
            json={**run, "thread_id": "t", "fmax": 0.05, "steps": 200},
        )
        client.post("/api/mlip/singlepoint", json=run)  # no chat
        client.post(
            "/api/structure-match",
            json={"mode": "formula", "formula": "NaCl", "thread_id": "t"},
        )
        client.post(
            "/api/chat/t/dft/downloads", json={"filename": "Si-scf_single_point.zip"}
        )
        for _ in range(3):  # running, done, done
            client.get(
                "/magnetic-orderings/rank/j1", headers={"X-Goldilocks-Chat": "t"}
            )
        _say(client, "What did I do?")
        _say(client, "Thanks.")

    assert _last_user_message(calls[0]) == (
        f"{HEADER}\n"
        "DFT Workbench:\n"
        "- downloaded Si-scf_single_point.zip\n"
        "- ranked the magnetic orderings with mMACE: "
        "afm-1 lowest, recommended; fm +10.1 meV/atom\n"
        "MLIP Playground:\n"
        "- Si.cif with mace_mp (fmax=0.05, steps=200, relax_mode=ionic): "
        "Geometry optimization: final energy -43.2000 eV, max force 0.0100 eV/Å.\n"
        "Find in Databases:\n"
        "- searched for NaCl: NaCl Fm-3m (Materials Cloud, JARVIS), failed: NOMAD\n"
        "\n"
        "What did I do?"
    )
    assert _last_user_message(calls[-1]) == "Thanks."
    # The chat's id stays with the agent.
    assert all("x-goldilocks-chat" not in map(str.lower, h) for h in forwarded)


def test_a_panel_event_is_one_line_of_the_note(tmp_path, monkeypatch) -> None:
    """A name the browser sends can't add lines to the note, and a download
    reports a file name only."""
    with _make_client(tmp_path, monkeypatch) as client:
        calls = _stub_litellm(monkeypatch)
        for filename in ("", "x" * 201):
            reply = client.post(
                "/api/chat/t/dft/downloads", json={"filename": filename}
            )
            assert reply.status_code == 422
        client.post(
            "/api/chat/t/dft/downloads", json={"filename": "Si\n- task: band.zip"}
        )
        _say(client, "Hi")

    assert _last_user_message(calls[0]).splitlines()[1:4] == [
        "DFT Workbench:",
        "- downloaded Si - task: band.zip",
        "",
    ]


def test_conversation_search_404s_in_the_shared_deployment(
    tmp_path, monkeypatch
) -> None:
    """Searching would read every visitor's chats on the shared server."""
    monkeypatch.setenv("GOLDILOCKS_AGENT_SHARED_DEPLOYMENT", "1")
    with _make_client(tmp_path, monkeypatch) as client:
        response = client.get("/api/conversations/search", params={"q": "x"})
        assert response.status_code == 404


@pytest.mark.parametrize(
    ("shared", "mlip_enabled", "installs"),
    [("0", "1", True), ("0", "0", False), ("1", "1", True), ("1", "0", False)],
)
def test_server_installs_mlip_at_startup_only_where_it_runs(
    tmp_path, monkeypatch, shared: str, mlip_enabled: str, installs: bool
) -> None:
    """#22: MLIP Playground's environment is installed when the server
    starts, not inside the first calculation -- and only where MLIP runs:
    enabled, and offered by this deployment's profile, which the website's
    is too since #160. Once installed, the first worker warms (#162)."""
    from goldilocks_agent.tools.mlip_playground import workers

    monkeypatch.setenv("GOLDILOCKS_AGENT_SHARED_DEPLOYMENT", shared)
    monkeypatch.setenv("GOLDILOCKS_AGENT_MLIP_ENABLED", mlip_enabled)
    client = _make_client(tmp_path, monkeypatch)
    started = []
    monkeypatch.setattr(
        "goldilocks_agent.tools.mlip_playground.environment.start_install",
        lambda on_ready=None: started.append(on_ready),
    )
    with client:
        assert started == ([workers.warm_standbys] if installs else [])


@pytest.mark.parametrize(
    ("error", "status"),
    [("MlipRequestRejected", 422), ("MlipBusy", 429), ("RuntimeError", 503)],
)
def test_mlip_routes_map_refusals_to_statuses(
    tmp_path, monkeypatch, error: str, status: int
) -> None:
    """Too large: 422; no room within the wait: 429 (#20); anything else the
    worker raises: 503. `detail` stays a string, which the panel shows."""
    from goldilocks_agent.tools.mlip_playground import limits

    monkeypatch.setenv("GOLDILOCKS_AGENT_SHARED_DEPLOYMENT", "0")
    exception = getattr(limits, error, RuntimeError)

    async def refuse(*args, **kwargs):
        raise exception("refused for a reason")

    monkeypatch.setattr("goldilocks_agent.tools.mlip_playground.client._run", refuse)
    with _make_client(tmp_path, monkeypatch) as client:
        response = client.post(
            "/api/mlip/singlepoint",
            json={"structure_content": "x", "structure_name": "x.cif"},
        )
    assert response.status_code == status
    assert response.json() == {"detail": "refused for a reason"}


def test_a_bad_mlip_device_stops_the_server_at_startup(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("GOLDILOCKS_AGENT_SHARED_DEPLOYMENT", "0")
    monkeypatch.setenv("GOLDILOCKS_AGENT_MLIP_ENABLED", "1")
    monkeypatch.setenv("GOLDILOCKS_AGENT_MLIP_DEVICE", "gpu")
    client = _make_client(tmp_path, monkeypatch)

    with pytest.raises(ValueError, match="GOLDILOCKS_AGENT_MLIP_DEVICE"), client:
        pass


def test_the_shared_deployments_mlip_routes_run_only_on_the_gpu(
    tmp_path, monkeypatch
) -> None:
    """Since #160 the website offers MLIP Playground, so its routes are open
    there. Without the GPU and its budget they refuse before any worker
    starts (#20, fail closed), whatever GOLDILOCKS_AGENT_MLIP_ENABLED says."""
    from goldilocks_agent.tools.mlip_playground import environment

    monkeypatch.setenv("GOLDILOCKS_AGENT_SHARED_DEPLOYMENT", "1")
    monkeypatch.setenv("GOLDILOCKS_AGENT_MLIP_ENABLED", "1")
    monkeypatch.delenv("GOLDILOCKS_AGENT_MLIP_DEVICE", raising=False)
    monkeypatch.delenv("GOLDILOCKS_AGENT_MLIP_GPU_POOL_GB", raising=False)
    monkeypatch.setattr(environment, "start_install", lambda on_ready=None: None)
    monkeypatch.setattr(environment, "check_ready", lambda: None)
    monkeypatch.setattr(environment, "janus_installed", lambda path: True)

    # A gate regression must fail here, not start a real janus-core worker.
    async def _worker_reached(job, gpu_gib):
        raise AssertionError(f"MLIP gate bypassed: worker reached with {job}")

    monkeypatch.setattr(
        "goldilocks_agent.tools.mlip_playground.workers.run_job", _worker_reached
    )
    structure = {"structure_content": "not a real cif", "structure_name": "x.cif"}
    neb = {
        "init_structure_content": "x",
        "init_structure_name": "a.cif",
        "final_structure_content": "y",
        "final_structure_name": "b.cif",
    }
    with _make_client(tmp_path, monkeypatch) as client:
        for path, body in [
            ("/api/mlip/singlepoint", structure),
            ("/api/mlip/geomopt", structure),
            ("/api/mlip/eos", structure),
            ("/api/mlip/neb", neb),
            ("/api/mlip/phonons", structure),
        ]:
            response = client.post(path, json=body)
            assert response.status_code == 503, path
            assert "GOLDILOCKS_AGENT_MLIP_DEVICE=cuda" in response.json()["detail"]


def test_the_web_build_offers_mlip_tools_behind_a_confirmation(
    tmp_path, monkeypatch
) -> None:
    """The website's chat model is offered `run_mlip_*` (#160), and a call
    still waits for the user's confirmation card before anything runs."""
    monkeypatch.setenv("GOLDILOCKS_AGENT_SHARED_DEPLOYMENT", "1")
    with _make_client(tmp_path, monkeypatch) as client:
        calls = _stub_litellm(
            monkeypatch,
            tool="run_mlip_singlepoint",
            arguments='{"file_name": "x.cif"}',
        )
        reply = client.post(
            "/api/chat",
            json={
                "thread_id": "t",
                "message": {"role": "user", "content": "Run MACE on x.cif."},
            },
        )
    offered = {t["function"]["name"] for t in calls[0]["tools"]}
    assert {
        "run_mlip_singlepoint",
        "run_mlip_geometry_optimization",
        "run_mlip_equation_of_state",
        "run_mlip_neb",
        "run_mlip_phonons",
    } <= offered
    assert "event: confirmation_needed" in reply.text
    assert "Unknown tool" not in reply.text


def test_the_history_carries_a_file_a_tool_call_added() -> None:
    """A reloaded chat lists a MACE relaxation's structure among its files
    (#160): the history's tool entry carries the artifact's file, which the
    model never saw."""
    from langchain_core.messages import ToolMessage

    from goldilocks_agent.server import _history_entry

    file = {"filename": "geo-opt-Si.cif", "content": "data_Si"}
    relaxed = ToolMessage(content="{}", tool_call_id="c1", artifact={"file": file})
    fetched = ToolMessage(content="{}", tool_call_id="c2")

    assert _history_entry(relaxed)["file"] == file
    assert "file" not in _history_entry(fetched)


def test_mlip_endpoint_degrades_clearly_when_not_configured(
    tmp_path, monkeypatch
) -> None:
    """No GOLDILOCKS_AGENT_MLIP_ENABLED in a fresh dev environment -- real
    code path, not a mock, exercising `client._require_enabled()`'s own
    RuntimeError, on the local version, which offers MLIP Playground."""
    monkeypatch.delenv("GOLDILOCKS_AGENT_SHARED_DEPLOYMENT", raising=False)
    monkeypatch.delenv("GOLDILOCKS_AGENT_MLIP_ENABLED", raising=False)
    with _make_client(tmp_path, monkeypatch) as client:
        response = client.post(
            "/api/mlip/singlepoint",
            json={"structure_content": "not a real cif", "structure_name": "x.cif"},
        )
        assert response.status_code == 503
        assert "GOLDILOCKS_AGENT_MLIP_ENABLED" in response.json()["detail"]


def test_conversation_reassign_and_delete_clears_checkpointer(
    tmp_path, monkeypatch
) -> None:
    with _make_client(tmp_path, monkeypatch) as client:
        project_a = client.post(
            "/api/projects", json={"name": "A", "color": "#3b82f6"}
        ).json()
        project_b = client.post(
            "/api/projects", json={"name": "B", "color": "#ef4444"}
        ).json()
        client.post(
            "/api/chat",
            json={
                "thread_id": "thread-1",
                "message": {"role": "user", "content": "Hello"},
                "project_id": project_a["id"],
            },
        )

        client.patch(
            "/api/conversations/thread-1", json={"project_id": project_b["id"]}
        )
        conversations = client.get("/api/conversations").json()
        assert conversations[0]["project_id"] == project_b["id"]

        client.delete("/api/conversations/thread-1")
        assert client.get("/api/conversations").json() == []

        history = client.get("/api/chat/thread-1").json()
        assert history["messages"] == []


def test_core_proxy_forwards_every_registered_path(tmp_path, monkeypatch) -> None:
    """Without this route, every one of these calls 404s/405s against
    goldilocks-agent's own SPA instead of ever reaching goldilocks-core --
    confirmed live 2026-09-25 in a real Docker deployment (`GET
    /capabilities` -> 404, `POST /inspect` -> 405). No real core process
    involved here -- `httpx.AsyncClient.request` is faked so this only
    checks the forwarding contract (method/path/body/response passthrough),
    not core's own behavior."""
    import httpx

    from goldilocks_agent import core_server

    calls = []

    async def fake_request(self, method, url, content=None, headers=None):
        calls.append((method, url, content))
        return httpx.Response(
            200,
            content=b'{"ok": true}',
            headers={"content-type": "application/json"},
        )

    monkeypatch.setattr(httpx.AsyncClient, "request", fake_request)

    job = "0123456789abcdef0123456789abcdef"
    with _make_client(tmp_path, monkeypatch) as client:
        for path in core_server.CORE_PROXIED_PATHS:
            response = client.get(path.replace("{job_id}", job))
            assert response.status_code == 200
            assert response.json() == {"ok": True}

        response = client.post("/inspect", content=b'{"a": 1}')
        assert response.status_code == 200
        # Cancelling a ranking job (goldilocks-core 0.3.1).
        response = client.delete(f"/magnetic-orderings/rank/{job}")
        assert response.status_code == 200

    assert ("GET", f"{core_server.CORE_SERVER_BASE_URL}/capabilities", b"") in calls
    assert (
        "DELETE",
        f"{core_server.CORE_SERVER_BASE_URL}/magnetic-orderings/rank/{job}",
        b"",
    ) in calls
    assert (
        "POST",
        f"{core_server.CORE_SERVER_BASE_URL}/inspect",
        b'{"a": 1}',
    ) in calls


def test_core_proxy_returns_a_clean_503_while_core_is_still_starting(
    tmp_path, monkeypatch
) -> None:
    """goldilocks-core is lazy-started and, with mMACE enabled, its cold
    start can take several minutes -- a request that lands during that
    window used to leak an unhandled `httpx.ConnectError` as a bare 500."""
    import httpx

    async def fake_request(self, method, url, content=None, headers=None):
        raise httpx.ConnectError("Connection refused", request=None)

    monkeypatch.setattr(httpx.AsyncClient, "request", fake_request)

    with _make_client(tmp_path, monkeypatch) as client:
        response = client.get("/capabilities")
        assert response.status_code == 503
        # Core's own envelope, the only error shape the Workbench's
        # HttpCoreClient reads its message from.
        error = response.json()["error"]
        assert error["kind"] == "core_unavailable"
        assert "still be starting" in error["message"]


def _stub_tool_loop(
    monkeypatch, *, per_reply: int = 1, wrap_up_text: str = "Done so far."
) -> list[dict]:
    """Replaces `litellm.acompletion` with a model that calls
    find_in_databases `per_reply` times in every reply, never stopping on
    its own. Asked to wrap up, it replies `wrap_up_text` and still asks for
    the calls, which the graph must drop. Returns the calls it gets."""
    calls: list[dict] = []

    def chunk(content=None, tool_calls=None):
        delta = SimpleNamespace(content=content, tool_calls=tool_calls)
        return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])

    async def acompletion(*, model, messages, tools, **_):
        calls.append({"messages": messages, "tools": tools})
        wrapping_up = "reply now, without calling a tool" in messages[0]["content"]
        chunks = [chunk(content=wrap_up_text)] if wrapping_up and wrap_up_text else []
        chunks += [
            chunk(
                tool_calls=[
                    SimpleNamespace(
                        index=i,
                        id=f"call-{len(calls)}-{i}",
                        function=SimpleNamespace(
                            name="find_in_databases", arguments='{"formula": "Si"}'
                        ),
                    )
                ]
            )
            for i in range(per_reply)
        ]

        async def stream():
            for c in chunks:
                yield c

        return stream()

    monkeypatch.setattr("goldilocks_agent.graph.litellm.acompletion", acompletion)
    monkeypatch.setattr("goldilocks_agent.graph.get_api_key", lambda provider: "k")
    return calls


def _count_dispatches(monkeypatch) -> list[dict]:
    from goldilocks_agent.tools import TOOL_DISPATCH

    dispatched: list[dict] = []

    async def find_in_databases(**kwargs):
        dispatched.append(kwargs)
        return {"groups": []}

    monkeypatch.setitem(TOOL_DISPATCH, "find_in_databases", find_in_databases)
    return dispatched


def _send(client, content: str = "Find Si.") -> str:
    reply = client.post(
        "/api/chat",
        json={"thread_id": "t", "message": {"role": "user", "content": content}},
    )
    return reply.text


def test_a_web_turn_stops_at_its_tool_budget_and_wraps_up(
    tmp_path, monkeypatch
) -> None:
    """Junwen, 2026-11-16: the website is a chatbot, not a long loop. A model
    that never stops calling tools gets its profile's budget, then is asked
    to wrap up; the turn ends on that reply, its tool calls dropped."""
    from goldilocks_agent.agent_profile import WEB

    monkeypatch.setenv("GOLDILOCKS_AGENT_SHARED_DEPLOYMENT", "1")
    dispatched = _count_dispatches(monkeypatch)
    with _make_client(tmp_path, monkeypatch) as client:
        calls = _stub_tool_loop(monkeypatch)
        text = _send(client)
        history = client.get("/api/chat/t").json()["messages"]
    assert len(dispatched) == WEB.max_tool_calls_per_turn
    assert len(calls) == WEB.max_tool_calls_per_turn + 1
    assert "reply now, without calling a tool" in calls[-1]["messages"][0]["content"]
    assert "reply now" not in calls[0]["messages"][0]["content"]
    assert history[-1] == {"role": "assistant", "content": "Done so far."}
    assert "⚠️" not in text


def test_calls_past_the_budget_are_refused_together(tmp_path, monkeypatch) -> None:
    """A reply asking for more calls than the budget has left: the ones
    within it run, the rest get an error in one step, and the model wraps
    up on its next call."""
    from goldilocks_agent.agent_profile import WEB

    monkeypatch.setenv("GOLDILOCKS_AGENT_SHARED_DEPLOYMENT", "1")
    dispatched = _count_dispatches(monkeypatch)
    with _make_client(tmp_path, monkeypatch) as client:
        calls = _stub_tool_loop(monkeypatch, per_reply=WEB.max_tool_calls_per_turn + 2)
        _send(client)
        history = client.get("/api/chat/t").json()["messages"]
    tool_messages = [m for m in history if m["role"] == "tool"]
    assert len(dispatched) == WEB.max_tool_calls_per_turn
    assert len(tool_messages) == WEB.max_tool_calls_per_turn + 2
    assert all("tool limit" in m["content"] for m in tool_messages[-2:])
    assert len(calls) == 2


def test_a_wrap_up_with_no_text_says_why_the_turn_stopped(
    tmp_path, monkeypatch
) -> None:
    from goldilocks_agent.agent_profile import WEB
    from goldilocks_agent.graph import _budget_reached_reply

    monkeypatch.setenv("GOLDILOCKS_AGENT_SHARED_DEPLOYMENT", "1")
    _count_dispatches(monkeypatch)
    with _make_client(tmp_path, monkeypatch) as client:
        _stub_tool_loop(monkeypatch, wrap_up_text="")
        text = _send(client)
        history = client.get("/api/chat/t").json()["messages"]
    assert history[-1] == {"role": "assistant", "content": _budget_reached_reply(WEB)}
    assert _budget_reached_reply(WEB) in "".join(
        data for event, data in _events(text) if event == "text"
    )


def test_the_recursion_limit_is_a_backstop_reported_as_a_warning(
    tmp_path, monkeypatch
) -> None:
    """With a budget the model never reaches, LangGraph's recursion limit
    from the profile still ends the turn, as a warning line, not a 500."""
    from dataclasses import replace

    from goldilocks_agent.agent_profile import WEB

    looping = replace(WEB, max_tool_calls_per_turn=100, recursion_limit=4)
    monkeypatch.setattr("goldilocks_agent.server.current_profile", lambda: looping)
    monkeypatch.setattr("goldilocks_agent.graph.current_profile", lambda: looping)
    _count_dispatches(monkeypatch)
    with _make_client(tmp_path, monkeypatch) as client:
        _stub_tool_loop(monkeypatch)
        text = _send(client)
    assert ("text", "⚠️ This turn took too many steps and was stopped.") in _events(text)


def test_a_generated_bundle_downloads_from_the_chat_until_it_is_deleted(
    tmp_path, monkeypatch
) -> None:
    """#142: dft_download_bundle keeps the bundle on the server and the
    chat's Download card links to it, so it survives a reload; deleting the
    conversation deletes it. A path outside the chat's bundles is refused."""
    structure = _fixture("structure")
    attached = (
        f"[Attached file: {structure['structure_name']}]\n"
        f"```cif\n{structure['structure_content']}```"
    )
    with _make_client(tmp_path, monkeypatch) as client:
        _stub_litellm(
            monkeypatch,
            batch=[
                (
                    "dft_open_structure",
                    json.dumps({"file_name": structure["structure_name"]}),
                ),
                ("dft_download_bundle", "{}"),
            ],
        )
        message = {"role": "user", "content": f"Input files please.\n\n{attached}"}
        frames = _events(
            client.post("/api/chat", json={"thread_id": "t-1", "message": message}).text
        )
        bundle = next(
            data["result"]
            for event, data in frames
            if event == "tool_result" and data["tool"] == "dft_download_bundle"
        )
        downloaded = client.get(bundle["download_url"])
        assert downloaded.status_code == 200
        assert downloaded.content == b"PK\x03\x04"
        assert (
            client.get("/api/chat/t-1/dft/bundles/..%2Fgoldilocks.db").status_code
            == 404
        )
        assert client.get("/api/chat/..%2F..%2Fx/dft/bundles/a.zip").status_code == 404
        assert client.delete("/api/conversations/t-1").status_code == 200
        assert client.get(bundle["download_url"]).status_code == 404
