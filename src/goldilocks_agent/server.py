"""Local HTTP bridge between the web UI and the graph.

Design doc 9: local server, 127.0.0.1 only. This is still not Step 1-4's
full agent server (no tool node, no core MCP, no six scientific-artifact
tables) -- but unlike the first cut of this file, it is no longer a
throwaway shim: it goes through the real `graph.py` object with a real
checkpointer, on the same `~/.goldilocks/goldilocks.db` the six tables
will eventually share. Nothing here needs to be ripped out when the tool
node and interrupt edge land -- it only needs extending.

Contract: the client sends ``{thread_id, message}`` -- one new message,
never the full transcript. The checkpointer, keyed by `thread_id`, is the
only place conversation history lives (design doc 16: "状态的真相只能有
一处"). Resending full history here would fight the checkpointer's
message dedup and duplicate turns.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import openai
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from langchain_core.messages import convert_to_openai_messages
from langgraph.errors import GraphRecursionError
from langgraph.types import Command
from pydantic import BaseModel, Field

from goldilocks_agent import chat_retention, core_server, store
from goldilocks_agent.agent_profile import current_profile
from goldilocks_agent.config import (
    ExperienceLevel,
    configured_providers,
    read_chat_retention,
    read_experience_level,
    read_mlip_device,
    read_mlip_enabled,
    read_mlip_gpu_pool_gb,
    read_mlip_max_jobs,
    read_mlip_standbys,
    read_shared_deployment_enabled,
    write_credential,
    write_experience_level,
)
from goldilocks_agent.core_api import CoreApi
from goldilocks_agent.dft_draft import DftDraftUpdate
from goldilocks_agent.graph import build_graph, open_checkpointer
from goldilocks_agent.tools import (
    MLIP_PLAYGROUND_TOOLS,
    mlip_playground,
    note as tools_note,
    structure_search,
)
from goldilocks_agent.tools.context import AgentServices
from goldilocks_agent.tools.dft_workbench import bundles, note as dft_note
from goldilocks_agent.tools.mlip_playground import (
    environment as mlip_environment,
    limits as mlip_limits,
    note as mlip_note,
    workers as mlip_workers,
)
from goldilocks_agent.tools.structure_search import jarvis_cache, note as search_note

logger = logging.getLogger(__name__)

# asyncio only holds a *weak* reference to a task -- without keeping our own
# strong reference somewhere, the background download below could be
# garbage-collected mid-flight. This set exists purely to hold that
# reference; entries remove themselves once done.
_background_tasks: set[asyncio.Task] = set()


@asynccontextmanager
async def lifespan(app: FastAPI):
    jarvis_cache.load()
    if not jarvis_cache.is_available():
        # First run on this machine: fetch the ~200MB dataset once, in the
        # background, so the app is usable immediately (Materials Cloud/
        # NOMAD/MP don't need it) instead of requiring a user to know about
        # a CLI command. `download_cache()` sets the in-memory cache itself
        # on completion, so JARVIS results start working with no restart.
        logger.info("JARVIS cache not found -- downloading in the background")
        task = asyncio.create_task(jarvis_cache.download_cache())
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)
    mlip_runs = read_mlip_enabled() and current_profile().offers(*MLIP_PLAYGROUND_TOOLS)
    if mlip_runs:
        # A bad MLIP setting stops the server here, not at a calculation.
        read_mlip_device()
        read_mlip_gpu_pool_gb()
        read_mlip_max_jobs()
        read_mlip_standbys()
        # MLIP Playground's janus-core environment and MACE model: installed
        # here, in the background, so no calculation request installs
        # several GB under its own timeout (#22). Chat and the other Tools
        # work meanwhile; MLIP calculations say they're still installing.
        # Then the first worker warms, so the first calculation finds the
        # model already loaded (#162).
        mlip_environment.start_install(on_ready=mlip_workers.warm_standbys)
    async with open_checkpointer() as checkpointer, store.open_store() as db:
        app.state.graph = build_graph(checkpointer)
        app.state.store = db
        # The chat's DFT Workbench tools call goldilocks-core themselves (#142).
        app.state.core = CoreApi()
        # The shared deployment keeps no chat longer than it's used
        # (chat_retention.py); a local build keeps its user's chats.
        retention = None
        if read_shared_deployment_enabled():
            retention = asyncio.create_task(
                chat_retention.run(checkpointer, db, read_chat_retention())
            )
        yield
        if retention is not None:
            retention.cancel()
        await app.state.core.aclose()
        await mlip_workers.shutdown()
    # Belt and suspenders alongside `core_server`'s own `atexit` hook (see
    # its docstring) -- covers the graceful-shutdown path explicitly too.
    core_server.shutdown()


app = FastAPI(lifespan=lifespan)


class ChatMessage(BaseModel):
    role: str
    # Plain string for the common text-only turn; a list of OpenAI-style
    # content parts (`{"type": "text", ...}` / `{"type": "image_url", ...}`)
    # when an image is attached -- Qwen3.8 is vision-capable and litellm's
    # ollama_chat provider accepts this shape as-is (verified 2026-09-15).
    content: str | list[dict]
    # What the chat bubble shows when it isn't `content`: an attached file's
    # name instead of its contents, a panel prompt's short sentence instead
    # of its data. Kept with the message in the checkpointer so a reloaded
    # chat shows it too; never sent to the model.
    display: str | None = None


class ChatRequest(BaseModel):
    thread_id: str
    # Exactly one of `message`/`resume` is set. `message` is the normal
    # "user sent a new turn" case. `resume` answers a pending interrupt and
    # carries no new message of its own; the graph was already paused
    # mid-turn waiting for exactly this: `{"approved": true}` (or false) for
    # a `confirmation_needed` card (design doc 17.10).
    message: ChatMessage | None = None
    resume: dict | None = None
    model_id: str | None = None
    # The shared deployment's per-tab Settings choice (design doc §19.2):
    # there, the server has no per-user place to keep it, so the browser
    # sends it with every request. Ignored by a local build, which reads its
    # own saved preference (see _experience_level_for).
    experience_level: ExperienceLevel | None = None
    # Sidebar index fields -- written to the `conversations` table, never
    # replayed into the graph. `title` is the client's already-computed
    # (truncated) title; `project_id` only takes effect the first time this
    # thread_id is seen (see store.touch_conversation).
    title: str | None = None
    project_id: str | None = None
    # Accepted but not yet used -- no tool routing or system-prompt customization
    # exists until the tool node lands (Step 3 proper).
    tool: str | None = None
    workspace_state: dict | None = None


class CredentialRequest(BaseModel):
    provider: str
    api_key: str


class ProjectCreate(BaseModel):
    name: str
    color: str
    description: str = ""


class ConversationUpdate(BaseModel):
    project_id: str | None = None


class PreferencesUpdate(BaseModel):
    experience_level: str


class MlipSinglePointRequest(BaseModel):
    # The chat the panel run belongs to, for the model's next note (#196).
    thread_id: str | None = None
    structure_content: str
    structure_name: str
    arch: str = "mace_mp"


class MlipGeomOptRequest(BaseModel):
    # The chat the panel run belongs to, for the model's next note (#196).
    thread_id: str | None = None
    structure_content: str
    structure_name: str
    arch: str = "mace_mp"
    fmax: float = 0.1
    steps: int = 1000
    relax_mode: str = "ionic"


class MlipEosRequest(BaseModel):
    # The chat the panel run belongs to, for the model's next note (#196).
    thread_id: str | None = None
    structure_content: str
    structure_name: str
    arch: str = "mace_mp"
    min_volume: float = 0.95
    max_volume: float = 1.05
    n_volumes: int = 7


class MlipNebRequest(BaseModel):
    # The chat the panel run belongs to, for the model's next note (#196).
    thread_id: str | None = None
    init_structure_content: str
    init_structure_name: str
    final_structure_content: str
    final_structure_name: str
    arch: str = "mace_mp"
    n_images: int = 15
    fmax: float = 0.1


class MlipPhononsRequest(BaseModel):
    # The chat the panel run belongs to, for the model's next note (#196).
    thread_id: str | None = None
    structure_content: str
    structure_name: str
    arch: str = "mace_mp"
    supercell: int = 2
    displacement: float = 0.01


class StructureMatchRequest(BaseModel):
    mode: str  # "file" | "formula"
    # The chat the panel search belongs to, for the model's next note (#196).
    thread_id: str | None = None
    formula: str | None = None
    # Matches the search panel's property filter chips -- same enum
    # (`tools/structure_search/tool.py`'s TOOL_SCHEMA) the LLM tool uses,
    # so panel-direct and chat-driven searches apply the same filter.
    properties: list[str] | None = None
    # "file" mode fields, accepted but not yet actionable -- see the 501 below.
    structure_content: str | None = None
    structure_name: str | None = None


class DftDownload(BaseModel):
    """A file the user downloaded from DFT Workbench's panel (#196)."""

    filename: str = Field(min_length=1, max_length=200)


_active_chat_requests = 0


def _chat_concurrency_limit() -> int:
    """0 = unlimited (unset by default -- local single-user mode never hits
    this). Design doc §19.7's own conclusion: a shared deployment's real
    safe concurrency needs measuring on the target VM, not guessing -- this
    is the knob for whatever number that measurement produces, not a
    pre-picked default."""
    raw = os.environ.get("GOLDILOCKS_AGENT_CHAT_CONCURRENCY_LIMIT")
    return int(raw) if raw else 0


def _reject_if_over_chat_concurrency_limit() -> None:
    limit = _chat_concurrency_limit()
    if limit and _active_chat_requests >= limit:
        raise HTTPException(
            status_code=429,
            detail="Too many concurrent requests right now -- try again shortly.",
        )


def _experience_level_for(request: ChatRequest) -> str | None:
    """The experience level the system prompt is pitched at (design doc 12.2).

    Local build: the saved preference, read server-side -- one source of
    truth (design doc 16), so changing it in Settings takes effect on the
    very next turn of every open chat. Shared deployment (§19.2): that one
    global file would apply one visitor's setting to every concurrent
    anonymous user, so it's never consulted there; the level the visitor's
    own tab sent is used instead.
    """
    if read_shared_deployment_enabled():
        return request.experience_level
    return read_experience_level()


async def _stream_reply(
    graph,
    thread_id: str,
    model_id: str | None,
    experience_level: str | None,
    *,
    message: dict | None = None,
    note: str | None = None,
    resume: dict | None = None,
) -> AsyncIterator[str]:
    config = {
        "configurable": {
            "thread_id": thread_id,
            "model_id": model_id,
            "experience_level": experience_level,
        },
        # A backstop for the profile's tool calls per turn (`graph.call_tool`),
        # which normally ends the turn first.
        "recursion_limit": current_profile().recursion_limit,
    }
    # A resume answers a pending interrupt (see ChatRequest) -- the graph is
    # already paused mid-turn, so there's no new message to feed in, only
    # the decision the paused `interrupt()` call is waiting on.
    graph_input = (
        Command(resume=resume) if resume is not None else {"messages": [message]}
    )
    if note:
        # The bubble shows the note the message carries at once (#196).
        frame = {"type": "tools_note", "note": note}
        yield f"event: tools_note\ndata: {json.dumps(frame)}\n\n"
    global _active_chat_requests
    _active_chat_requests += 1
    try:
        async for chunk in graph.astream(
            graph_input,
            config=config,
            stream_mode="custom",
            # What the chat's DFT Workbench tools change and call (#142).
            context=AgentServices(store=app.state.store, core=app.state.core),
        ):
            # Plain text deltas (the common case) are un-typed strings from
            # `writer(delta.content)`; `call_tool` also emits typed
            # dict chunks (`tool_status`/`tool_result`) for the frontend's
            # SSE `event:` handlers -- design doc 12.3's "one status line,
            # never the raw args/results, in chat" plus panel-sync both ride
            # this same distinction.
            if isinstance(chunk, dict) and "type" in chunk:
                yield f"event: {chunk['type']}\ndata: {json.dumps(chunk)}\n\n"
            else:
                yield f"data: {json.dumps(chunk)}\n\n"
        # `astream` above just ends, with no special chunk, the moment a node
        # calls `interrupt()` -- the pending confirmation only shows up in
        # the graph's checkpointed state, so it has to be fetched separately
        # rather than caught mid-stream (design doc 17.10's confirmation card).
        snapshot = await graph.aget_state(config)
        if snapshot.next:
            pending = snapshot.tasks[0].interrupts[0].value
            yield f"event: confirmation_needed\ndata: {json.dumps(pending)}\n\n"
    except openai.OpenAIError as exc:
        # litellm normalizes every provider's errors onto the openai-sdk hierarchy,
        # so this catches bad/missing API keys, unknown models, timeouts, etc.
        # uniformly, whichever provider the caller was routed to.
        yield f"data: {json.dumps(f'⚠️ {exc}')}\n\n"
    except GraphRecursionError:
        stopped = "⚠️ This turn took too many steps and was stopped."
        yield f"data: {json.dumps(stopped)}\n\n"
    finally:
        _active_chat_requests -= 1
    yield "data: [DONE]\n\n"


@app.post("/api/chat")
async def chat(request: ChatRequest) -> StreamingResponse:
    _reject_if_over_chat_concurrency_limit()
    if read_shared_deployment_enabled():
        # Keeps the thread from being deleted as idle (chat_retention.py).
        await store.touch_chat_activity(app.state.store, request.thread_id)
    if request.resume is not None:
        # Answering a pending confirmation card isn't a new conversation
        # turn from the sidebar's point of view -- nothing to (re)index.
        return StreamingResponse(
            _stream_reply(
                app.state.graph,
                request.thread_id,
                request.model_id,
                _experience_level_for(request),
                resume=request.resume,
            ),
            media_type="text/event-stream",
        )
    if request.message is None:
        raise HTTPException(status_code=400, detail="message or resume is required")
    # Indexed before the model call, not after -- a chat that errors mid-stream
    # still happened and still belongs in the sidebar (design doc 16: the index
    # tracks conversations, not successful completions). Skipped entirely in
    # the shared deployment: there's no sidebar to show it in there (§19.2),
    # and it would otherwise grow an unbounded shared `conversations` table
    # out of anonymous, ephemeral, per-tab sessions.
    if not read_shared_deployment_enabled():
        content = request.message.content
        fallback_title = content[:48] if isinstance(content, str) else "New chat"
        await store.touch_conversation(
            app.state.store,
            request.thread_id,
            title=request.title or fallback_title or "New chat",
            project_id=request.project_id,
        )
    # What the user changed in the Tools since the model's last turn goes
    # ahead of their text (#196).
    message = request.message.model_dump(exclude_none=True)
    note = await tools_note.take(app.state.store, request.thread_id)
    if note:
        message = tools_note.with_note(message, note)
    return StreamingResponse(
        _stream_reply(
            app.state.graph,
            request.thread_id,
            request.model_id,
            _experience_level_for(request),
            message=message,
            note=note,
        ),
        media_type="text/event-stream",
    )


@app.get("/api/chat/{thread_id}")
async def get_chat_history(thread_id: str) -> dict:
    """Rehydrate a conversation's messages from the checkpointer.

    The sidebar's `conversations` row only has title/timestamps -- the
    actual transcript lives solely in the checkpointer (design doc 16:
    "状态的真相只能有一处"), so reopening a past chat means reading it
    from there, not from a second copy.
    """
    config = {"configurable": {"thread_id": thread_id}}
    snapshot = await app.state.graph.aget_state(config)
    messages = snapshot.values.get("messages", []) if snapshot.values else []
    return {"messages": [_history_entry(message) for message in messages]}


@app.get("/api/chat/{thread_id}/dft/draft")
async def get_dft_draft(thread_id: str) -> dict:
    """The chat's DFT Workbench draft (dft_draft.py), or null before anything
    was set: the panel replays it on reload and on switching chats (#142)."""
    return {"draft": await store.get_dft_draft(app.state.store, thread_id)}


@app.put("/api/chat/{thread_id}/dft/draft", response_model=None)
async def put_dft_draft(thread_id: str, update: DftDraftUpdate) -> dict | JSONResponse:
    """Replaces the chat's DFT Workbench draft, if `base_revision` is still its
    revision. Otherwise 409 with the draft that is there, for the caller to
    replay before changing anything else (design doc 3.3: a stale writer
    never overwrites newer state)."""
    if read_shared_deployment_enabled():
        # Panel edits are activity too: keeps the thread from being deleted
        # as idle (chat_retention.py) while only the panel is used.
        await store.touch_chat_activity(app.state.store, thread_id)
    saved, draft = await store.put_dft_draft(
        app.state.store,
        thread_id,
        update.draft.model_dump(),
        update.base_revision,
    )
    if not saved:
        return JSONResponse(
            status_code=409,
            content={
                "detail": f"The draft changed since revision {update.base_revision}.",
                "draft": draft,
            },
        )
    return {"draft": draft}


@app.get("/api/chat/{thread_id}/dft/bundles/{filename}")
async def download_dft_bundle(thread_id: str, filename: str) -> FileResponse:
    """A bundle the chat's dft_download_bundle generated (#142): its Download
    card links here, so the file is still there after a reload."""
    try:
        path = bundles.bundle_path(thread_id, filename)
    except ValueError:
        path = None
    if path is None:
        raise HTTPException(status_code=404, detail="No such bundle in this chat.")
    return FileResponse(path, media_type="application/zip", filename=filename)


@app.post("/api/chat/{thread_id}/dft/downloads")
async def note_dft_download(thread_id: str, download: DftDownload) -> dict:
    """The browser reports a file the user downloaded from DFT Workbench's
    panel, for the chat model's next note (#196). Only the browser sees it:
    the panel's Download saves the preview it already fetched."""
    await _note_panel_event(
        thread_id, "dft_workbench", dft_note.download_line(download.filename)
    )
    return {"ok": True}


def _history_entry(message) -> dict:
    """`message` in OpenAI format, with the `display` text the user's chat
    bubble showed when it was sent, if it had one, the note of Tools changes
    it carried (`tools_note`, #196), and the structure file a tool call
    added to the chat (its artifact's `file`, #160), which the browser lists
    among the chat's structures."""
    entry = convert_to_openai_messages(message)
    for key in ("display", "tools_note"):
        if message.additional_kwargs.get(key):
            entry[key] = message.additional_kwargs[key]
    artifact = getattr(message, "artifact", None)
    if isinstance(artifact, dict) and isinstance(artifact.get("file"), dict):
        entry["file"] = artifact["file"]
    return entry


@app.post("/api/credentials")
async def save_credential(request: CredentialRequest) -> dict:
    # `~/.config/goldilocks/config.toml` is one file on the server, not a
    # per-thread/per-user store (unlike the checkpointer) -- letting any
    # visitor write to it in the shared deployment would mean the first
    # person who opens Settings sets everyone else's provider key (their own
    # account gets billed for the whole instance's traffic, silently). This
    # deployment mode is LLM-locked to a fixed local model precisely so this
    # can't come up (see resolve_model()'s env-var override) -- rejecting
    # here too is defense in depth, not just the frontend happening not to
    # show the field, same reasoning as `_reject_in_shared_deployment` below
    # for projects/conversations.
    _reject_in_shared_deployment()
    write_credential(request.provider, request.api_key)
    return {"ok": True}


@app.get("/api/credentials")
async def get_credentials_status() -> dict[str, bool]:
    """Presence per provider only -- never returns the key itself."""
    _reject_in_shared_deployment()
    return configured_providers()


@app.get("/api/preferences")
async def get_preferences() -> dict:
    _reject_in_shared_deployment()
    return {"experience_level": read_experience_level()}


@app.post("/api/preferences")
async def save_preferences(request: PreferencesUpdate) -> dict:
    # One file on the server: in the shared deployment, every visitor would
    # be writing the same preference (§19.2). Each tab sends its own level
    # with its chat requests there instead.
    _reject_in_shared_deployment()
    try:
        write_experience_level(request.experience_level)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True}


def _reject_in_shared_deployment() -> None:
    """`projects`/`conversations` have no per-user column and never will
    (design doc §19.2) -- on a shared server, listing "all rows" means
    listing everyone's chat history. This isn't a cosmetic gap the frontend
    just happens not to expose in that build; a stray direct call has to be
    refused here too."""
    if read_shared_deployment_enabled():
        raise HTTPException(
            status_code=404,
            detail="Not available in the shared deployment (no account system).",
        )


@app.get("/api/projects")
async def list_projects() -> list[dict]:
    _reject_in_shared_deployment()
    return await store.list_projects(app.state.store)


@app.post("/api/projects")
async def create_project(request: ProjectCreate) -> dict:
    _reject_in_shared_deployment()
    return await store.create_project(
        app.state.store, request.name, request.color, request.description
    )


@app.delete("/api/projects/{project_id}")
async def delete_project(project_id: str) -> dict:
    _reject_in_shared_deployment()
    await store.delete_project(app.state.store, project_id)
    return {"ok": True}


@app.get("/api/conversations")
async def list_conversations() -> list[dict]:
    _reject_in_shared_deployment()
    return await store.list_conversations(app.state.store)


@app.get("/api/conversations/search")
async def search_conversations(q: str) -> list[str]:
    """Ids of the chats whose title, or a message the user or the assistant
    wrote, contains `q`, ignoring case. Tool results (structure files, JSON)
    are left out: searching "Si" would otherwise match nearly every chat.
    Reads each chat's latest checkpoint; a local build holds one person's
    chats, so a scan is fine."""
    _reject_in_shared_deployment()
    needle = q.strip().casefold()
    if not needle:
        return []
    hits = []
    for conversation in await store.list_conversations(app.state.store):
        if needle in conversation["title"].casefold():
            hits.append(conversation["id"])
            continue
        config = {"configurable": {"thread_id": conversation["id"]}}
        snapshot = await app.state.graph.aget_state(config)
        messages = (snapshot.values or {}).get("messages", [])
        if any(needle in _written_text(m).casefold() for m in messages):
            hits.append(conversation["id"])
    return hits


def _written_text(message) -> str:
    """What the user or the assistant wrote in `message`: a user message's
    bubble text when it had one (an attached file's name, not its
    contents), its text parts when it has an image; empty for a tool
    result."""
    if message.type not in ("human", "ai"):
        return ""
    if message.additional_kwargs.get("display"):
        return message.additional_kwargs["display"]
    if isinstance(message.content, str):
        return message.content
    return " ".join(
        part.get("text", "") for part in message.content if isinstance(part, dict)
    )


@app.patch("/api/conversations/{conversation_id}")
async def update_conversation(
    conversation_id: str, request: ConversationUpdate
) -> dict:
    _reject_in_shared_deployment()
    await store.set_conversation_project(
        app.state.store, conversation_id, request.project_id
    )
    return {"ok": True}


@app.delete("/api/conversations/{conversation_id}")
async def delete_conversation(conversation_id: str) -> dict:
    _reject_in_shared_deployment()
    checkpointer = app.state.graph.checkpointer
    if checkpointer is None:
        raise HTTPException(status_code=500, detail="checkpointer not configured")
    await store.delete_conversation(app.state.store, conversation_id)
    await store.delete_dft_draft(app.state.store, conversation_id)
    await store.delete_tool_note_events(app.state.store, conversation_id)
    bundles.delete_bundles(conversation_id)
    await checkpointer.adelete_thread(conversation_id)
    return {"ok": True}


@app.post("/api/structure-match")
async def structure_match(
    request: StructureMatchRequest,
) -> structure_search.GroupedSearchResult:
    if request.mode == "file":
        # Not blocked on core (2026-09-15: corrected an earlier wrong note
        # here) -- the old webapp's file mode only used
        # `goldilocks_core.structure.{features,io}` for plain
        # pymatgen/spglib operations (Structure.from_file + SpacegroupAnalyzer
        # + Composition), the same things `query.py`'s formula mode already
        # does with zero core dependency. This is just not implemented yet,
        # a scoping choice, not something waiting on the core MCP client.
        raise HTTPException(
            status_code=501,
            detail="File-based structure matching isn't implemented yet.",
        )
    if request.mode != "formula":
        raise HTTPException(status_code=400, detail=f"Unknown mode: {request.mode!r}")
    if not request.formula:
        raise HTTPException(status_code=400, detail="formula required for formula mode")
    try:
        result = await structure_search.find_in_databases(
            request.formula, request.properties
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await _note_panel_event(
        request.thread_id,
        "structure_search",
        search_note.search_line(result, request.properties),
    )
    return result


@app.get("/api/fetch-structure")
async def fetch_structure(
    source: str, entry_id: str
) -> structure_search.FetchedStructure:
    try:
        return await structure_search.fetch_structure(source, entry_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        # Missing API key / JARVIS cache not downloaded -- misconfigured, not missing.
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502, detail=f"Failed to fetch from {source}: {exc}"
        ) from exc


def _reject_mlip_unless_offered() -> None:
    """The panel's routes follow the profile: a deployment whose profile
    doesn't offer MLIP Playground's tools refuses them too, whatever
    `GOLDILOCKS_AGENT_MLIP_ENABLED` says. Both profiles offer them since
    #160; on the shared deployment `client._require_enabled` then insists on
    the GPU and its budget."""
    if not current_profile().offers(*MLIP_PLAYGROUND_TOOLS):
        raise HTTPException(
            status_code=404,
            detail="MLIP Playground isn't offered by this deployment.",
        )


def _mlip_response(result) -> dict:
    return {"raw": result.model_dump(), "summary": result.summary()}


async def _note_panel_event(
    thread_id: str | None, tool: str, line: str, key: str | None = None
) -> None:
    """Records what the user did in a Tool's panel in `thread_id`, for the
    chat model's next note (#196); nothing for a request with no chat. The
    line is made one line, since names in it come from the request. The
    website counts it as the chat's activity too (chat_retention.py)."""
    if not thread_id:
        return
    if read_shared_deployment_enabled():
        await store.touch_chat_activity(app.state.store, thread_id)
    await store.add_tool_note_event(
        app.state.store, thread_id, tool, " ".join(line.split()), key
    )


async def _run_mlip(
    coro, request: BaseModel, structure: str, settings: tuple[str, ...] = ()
) -> dict:
    """Shared error translation for the 5 routes below -- no confirmation
    gate here (unlike the LLM tool-calling path in graph.py): clicking "Run
    calculation" in the panel *is* the user's explicit local action, same
    reasoning as `/api/structure-match` needing none. A run made for a chat
    goes in its model's next note, with `structure` and the request's
    `settings` (#196)."""
    try:
        result = await coro
    except mlip_limits.MlipRequestRejected as exc:
        # Too large, a non-positive count, an unreadable structure (#20).
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except mlip_limits.MlipBusy as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except RuntimeError as exc:
        # Not enabled, still installing, or the worker failed or timed out.
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    response = _mlip_response(result)
    await _note_panel_event(
        request.thread_id,
        "mlip_playground",
        mlip_note.run_line(
            structure,
            request.arch,
            request.model_dump(include=set(settings)),
            response["summary"],
        ),
    )
    return response


@app.post("/api/mlip/singlepoint")
async def mlip_singlepoint(request: MlipSinglePointRequest) -> dict:
    _reject_mlip_unless_offered()
    return await _run_mlip(
        mlip_playground.run_singlepoint(
            request.structure_content, request.structure_name, request.arch
        ),
        request,
        request.structure_name,
    )


@app.post("/api/mlip/geomopt")
async def mlip_geomopt(request: MlipGeomOptRequest) -> dict:
    _reject_mlip_unless_offered()
    return await _run_mlip(
        mlip_playground.run_geometry_optimization(
            request.structure_content,
            request.structure_name,
            request.arch,
            request.fmax,
            request.steps,
            request.relax_mode,
        ),
        request,
        request.structure_name,
        ("fmax", "steps", "relax_mode"),
    )


@app.post("/api/mlip/eos")
async def mlip_eos(request: MlipEosRequest) -> dict:
    _reject_mlip_unless_offered()
    return await _run_mlip(
        mlip_playground.run_equation_of_state(
            request.structure_content,
            request.structure_name,
            request.arch,
            request.min_volume,
            request.max_volume,
            request.n_volumes,
        ),
        request,
        request.structure_name,
        ("min_volume", "max_volume", "n_volumes"),
    )


@app.post("/api/mlip/neb")
async def mlip_neb(request: MlipNebRequest) -> dict:
    _reject_mlip_unless_offered()
    return await _run_mlip(
        mlip_playground.run_neb(
            request.init_structure_content,
            request.init_structure_name,
            request.final_structure_content,
            request.final_structure_name,
            request.arch,
            request.n_images,
            request.fmax,
        ),
        request,
        f"{request.init_structure_name} → {request.final_structure_name}",
        ("n_images", "fmax"),
    )


@app.post("/api/mlip/phonons")
async def mlip_phonons(request: MlipPhononsRequest) -> dict:
    _reject_mlip_unless_offered()
    return await _run_mlip(
        mlip_playground.run_phonons(
            request.structure_content,
            request.structure_name,
            request.arch,
            request.supercell,
            request.displacement,
        ),
        request,
        request.structure_name,
        ("supercell", "displacement"),
    )


@app.post("/api/core-server/ensure")
async def core_server_ensure() -> dict:
    """The frontend calls this when DFT Workbench opens (inline or
    full-page), before a chat DFT tool runs, and on page load when it has a
    saved DFT Workbench state to restore -- lazily ensures goldilocks-core's
    own HTTP backend (`goldilocks serve http`, embedding-target for the
    `goldilocks-workbench` npm package) is running, local/desktop deployment
    only (see `core_server`'s module docstring). Non-blocking: returns immediately
    with the current status; the frontend polls this same route until it
    reports ``ready``/``error``/``not_configured`` rather than waiting on
    one long request."""
    return core_server.ensure_running()


_CORE_PROXY_HOP_BY_HOP_HEADERS = {
    "content-length",
    "transfer-encoding",
    "connection",
    "host",
}

# The chat a DFT Workbench request to core comes from: each chat's embedded
# Workbench sends it (#196), and it isn't forwarded to core.
CORE_PROXY_CHAT_HEADER = "x-goldilocks-chat"
_RANKING_STATUS_PATH = "/magnetic-orderings/rank/"


async def _note_panel_ranking(
    thread_id: str, request: Request, core_response: httpx.Response
) -> None:
    """An mMACE ranking the chat's panel ran goes in the model's next note
    once core reports it done, once per job (#196). The structure named is
    the one the chat's draft has open."""
    path = request.url.path
    if (
        request.method != "GET"
        or not path.startswith(_RANKING_STATUS_PATH)
        or core_response.status_code != 200
    ):
        return
    try:
        status = core_response.json()
    except ValueError:
        return
    if (
        not isinstance(status, dict)
        or status.get("state") != "done"
        or not isinstance(status.get("report"), dict)
    ):
        return
    draft = await store.get_dft_draft(app.state.store, thread_id) or {}
    structure = draft.get("structure") or {}
    await _note_panel_event(
        thread_id,
        "dft_workbench",
        dft_note.ranking_line(status["report"], structure.get("structure_name")),
        key=f"ranking:{path.removeprefix(_RANKING_STATUS_PATH)}",
    )


async def _proxy_to_core(request: Request) -> Response:
    """Forwards one of `core_server.CORE_PROXIED_PATHS` to goldilocks-core's
    own HTTP backend (`core_server.ensure_running()`'s spawned process,
    same container in Docker, `127.0.0.1:8000`) -- see that module's own
    comment for why this exists: the embedded `goldilocks-workbench`
    frontend calls these paths relative to its own origin, which a dev
    server's proxy handles but a built/production deployment has no dev
    server to do for it. One handler registered once per path in
    `CORE_PROXIED_PATHS` below, not a catch-all -- this only ever forwards
    the exact known set, everything else still falls through to the SPA
    mount (registered after this, so it never shadows these).

    goldilocks-core isn't always there to answer yet: `ensure_running()` is
    lazy (only triggered by `/api/core-server/ensure`, called when the
    frontend opens the DFT Workbench Tool) and, with mMACE enabled, its
    first-ever cold start can take several minutes. The frontend's own
    polling already waits for `coreServerStatus.status == "ready"` before
    mounting anything that calls these paths, but that's a client-side
    convention, not something this route can rely on (a stale tab, a
    direct call, anything). Without a `try`/`except` here, a plain
    `httpx.ConnectError` during that window used to propagate unhandled
    and surface as a bare, uninformative 500.
    """
    try:
        async with httpx.AsyncClient(timeout=None) as client:
            core_response = await client.request(
                request.method,
                f"{core_server.CORE_SERVER_BASE_URL}{request.url.path}",
                content=await request.body(),
                headers={
                    k: v
                    for k, v in request.headers.items()
                    if k.lower() not in _CORE_PROXY_HOP_BY_HOP_HEADERS
                    and k.lower() != CORE_PROXY_CHAT_HEADER
                },
            )
    except httpx.HTTPError:
        # In core's own error envelope, so the embedded Workbench's banner
        # shows this message rather than a generic "rejected the request
        # (503)" -- its HttpCoreClient only reads `{"error": {...}}` bodies.
        return JSONResponse(
            status_code=503,
            content={
                "error": {
                    "kind": "core_unavailable",
                    "message": (
                        "goldilocks-core isn't answering yet -- it may still be "
                        "starting (mMACE's first-time setup can take several "
                        "minutes). Wait for the Tool's own status message and "
                        "retry."
                    ),
                    "details": {},
                }
            },
        )
    thread_id = request.headers.get(CORE_PROXY_CHAT_HEADER)
    if thread_id:
        await _note_panel_ranking(thread_id, request, core_response)
    return Response(
        content=core_response.content,
        status_code=core_response.status_code,
        headers={
            k: v
            for k, v in core_response.headers.items()
            if k.lower() not in _CORE_PROXY_HOP_BY_HOP_HEADERS
        },
        media_type=core_response.headers.get("content-type"),
    )


for _core_path in core_server.CORE_PROXIED_PATHS:
    app.add_api_route(
        _core_path,
        _proxy_to_core,
        # DELETE cancels a ranking job (/magnetic-orderings/rank/{job_id}).
        methods=["GET", "POST", "DELETE"],
        name=f"proxy_to_core{_core_path.replace('/', '_').replace('-', '_')}",
    )


# Opt-in only (unset in normal dev, where the frontend is vite's own dev
# server) -- the Docker image sets this to the built `app/dist` it copies
# in, so the same FastAPI process can serve the SPA alongside `/api/*`.
# Mounted last so it doesn't shadow any route registered above.
_STATIC_DIR = os.environ.get("GOLDILOCKS_AGENT_STATIC_DIR")
if _STATIC_DIR and Path(_STATIC_DIR).is_dir():
    app.mount("/", StaticFiles(directory=_STATIC_DIR, html=True), name="frontend")
