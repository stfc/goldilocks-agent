"""LangGraph graph: ``llm`` node, ``tool`` node, plus an interrupt inside
``tool`` for confirmation-gated calls (design doc 17.3/17.4/17.10).

The first plan called for an ``llm`` node, a ``tool`` node, and an
``interrupt`` edge. MLIP Playground
(2026-09-15) is the first Tool that needs one -- every tool name in
`goldilocks_agent.tools.CONFIRMATION_REQUIRED_TOOLS` pauses via
`langgraph.types.interrupt()` inside `call_tool` before it runs, every
single call (the user's explicit choice: consent is never remembered
across calls in the same chat, unlike e.g. a one-time file-import
authorization). No dedicated graph node/edge was needed for this --
`interrupt()` just pauses mid-node, so the graph shape (2 nodes, one
conditional edge) is unchanged.

Because LangGraph replays a node's whole function body from the top on
each resume, `call_tool` handles exactly *one* tool call per execution,
never the whole batch on `state["messages"][-1].tool_calls` in a Python
loop (2026-09-28, fixed in c7bfc57): a loop with two-or-more interrupt-gated calls in
one execution replays every already-answered call's code -- including its
real dispatch (`await fn(**call["args"])`), not just its `writer()` status
-- every time a *later* call's interrupt resolves. For a real side effect
(an actual MACE run, an actual Materials Project request) that means
genuine duplicate execution, not just a duplicate status line. `route_after_tool`
sends control back to `tool` for the next still-unanswered call (found via
`_find_next_tool_call`, diffing tool call ids already answered from the
`ToolMessage`s LangGraph's `add_messages` has accumulated), or on to `llm`
once none remain -- so a turn with several gated calls still pauses once
per call, in sequence, but each pause lives in its own node execution with
at most one `interrupt()` and nothing risky before or after it.
`server.py`/the frontend still see one interrupt event at a time, same as
before -- this is purely a `graph.py`-internal restructuring, no wire
protocol change.

Conversation engine, not a contract model: no ``target_contract``, never
refuses to answer (see design doc 11.3).

Checkpointer is not optional scaffolding: design doc 16 ("状态的真相只能
有一处") makes the checkpointer the *only* place conversation/graph state
lives -- callers pass a ``thread_id`` and only the new message, never the
full history, or they'll fight the checkpointer's own message dedup.
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.metadata import PackageNotFoundError, version as package_version
from typing import Any
from urllib.parse import urlparse

import litellm
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    ToolMessage,
    convert_to_openai_messages,
)
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.types import interrupt

from goldilocks_agent import store
from goldilocks_agent.agent_profile import AgentProfile, current_profile
from goldilocks_agent.config import get_api_key
from goldilocks_agent.tools import (
    CONFIRMATION_LABELS,
    CONFIRMATION_REQUIRED_TOOLS,
    CONTEXT_TOOLS,
    ORIGIN_AUDITED_TOOLS,
    TOOL_DISPATCH,
)
from goldilocks_agent.tools.context import AgentServices, ToolContext

# Registered under this exact name by `ollama pull qwen3.8` -- Ollama's own
# official library entry (ollama.com/library/qwen3.8), not a third-party
# HuggingFace GGUF passthrough (2026-09-15: found and corrected after
# initially missing that Ollama carries this model under its own top-level
# name rather than as a size tag under `qwen3`). Not our fine-tune, so no
# PSDI verification chain (design doc 11.4, 2026-09-15 amendment) --
# model_identity_pinned must be recorded false wherever this gets logged.
LOCAL_MODEL = "ollama_chat/qwen3.8:latest"

OPENCODE_GO_API_BASE = "https://opencode.ai/inference/go/v1"

# Frontend model-selector id -> (credential provider, litellm model string).
# `app/src/App.jsx`'s `MODEL_GROUPS` is the source of these ids.
# ⚠️ "anthropic" and "google" have been verified against a real API call
# (2026-09-15, user's own key -- google's first string, `gemini-2.0-flash`,
# was rejected by Google's own API with a 404 naming `gemini-3.6-flash` as
# the replacement, which is what's recorded below). "openai" is still an
# unverified best-effort guess -- expect to correct it the first time
# someone actually tests an OpenAI key.
CLOUD_MODELS = {
    "anthropic-claude": ("anthropic", "anthropic/claude-sonnet-5"),
    "openai-gpt": ("openai", "openai/gpt-4o"),
    "google-gemini": ("google", "gemini/gemini-3.6-flash"),
    "opencode-go-glm": ("opencode_go", "hosted_vllm/glm-5.3"),
    "opencode-go-qwen": ("opencode_go", "hosted_vllm/qwen4-max"),
    "opencode-go-kimi": ("opencode_go", "hosted_vllm/kimi-k3.1-pro"),
}


def _is_opencode_host(api_base: str) -> bool:
    host = urlparse(api_base).hostname or ""
    return host == "opencode.ai" or host.endswith(".opencode.ai")


def _opencode_request_headers(thread_id: str) -> dict[str, str]:
    """OpenCode Go asks clients to identify themselves with their own
    user agent and to send a stable per-conversation session id, so it can
    route a conversation efficiently (its docs: "Where can I use it?")."""
    try:
        version = package_version("goldilocks-agent")
    except PackageNotFoundError:
        version = "0"
    return {
        "x-opencode-session": thread_id,
        "User-Agent": f"goldilocks-agent/{version}",
    }


# qwen3.8's non-thinking sampling, from its model card. Ollama's built-in
# temperature 1.0 / top_p 0.95, and vLLM's default from the checkpoint's
# generation config, are its thinking-mode values (top_k 20 is the same in
# both).
_QWEN_NON_THINKING_SAMPLING = {"temperature": 0.7, "top_p": 0.8}


def _self_hosted_options(model: str) -> dict:
    """litellm kwargs for a self-hosted model: answer without thinking first.

    Junwen, 2026-11-09 (#76). The agent never shows reasoning -- `call_llm`
    reads only `delta.content` -- so qwen3.8's default thinking was pure
    wait: 85% of generation time on the STFC VM (p95 reply 64 s), with
    nothing on screen. On Ollama, litellm turns a `reasoning_effort` outside
    low/medium/high into `think: false`; models that can't think accept it
    too (checked with ministral-3:3b). vLLM ignores that: its server turns
    thinking off for every request instead (`--default-chat-template-kwargs`
    in deploy/stfc-cloud/docker-compose.yml). Either way, qwen3.8 also needs
    its non-thinking sampling.
    """
    options: dict = (
        {"reasoning_effort": "none"} if model.startswith("ollama_chat/") else {}
    )
    if "qwen3.8" in model.lower():
        options |= _QWEN_NON_THINKING_SAMPLING
    return options


def resolve_model(
    model_id: str | None = None, thread_id: str | None = None
) -> tuple[str, dict]:
    """Pick the conversation engine model and any extra litellm kwargs (e.g. api_key).

    `GOLDILOCKS_AGENT_MODEL` env var wins over everything (dev/test escape hatch,
    and also how the STFC Cloud shared deployment points at vLLM instead of
    Ollama -- `GOLDILOCKS_AGENT_MODEL=hosted_vllm/<model>` plus `VLLM_API_BASE`).
    Otherwise: a recognized cloud `model_id` routes to that provider using its
    stored credential (design doc 11.2); anything else falls back to local Ollama.
    An OpenCode Go model goes to the `OPENCODE_GO_API_BASE` environment
    variable's address, else to OpenCode's own, with the key saved under
    `opencode_go`.

    A request to an endpoint on opencode.ai (an OpenCode Go model, or a
    `hosted_vllm/` override whose `VLLM_API_BASE` is there) also carries
    `x-opencode-session` (the `thread_id`, when given) and a goldilocks-agent
    `User-Agent`; no other host gets them.
    """
    override = os.environ.get("GOLDILOCKS_AGENT_MODEL")
    if override:
        extra = {}
        # litellm's `hosted_vllm/` provider (for a self-hosted OpenAI-compatible
        # vLLM server) needs an explicit `api_base` kwarg -- unlike `ollama_chat/`,
        # it doesn't read a well-known env var on its own.
        if override.startswith("hosted_vllm/"):
            api_base = os.environ.get("VLLM_API_BASE")
            if api_base:
                extra["api_base"] = api_base
                if thread_id and _is_opencode_host(api_base):
                    extra["extra_headers"] = _opencode_request_headers(thread_id)
        if override.startswith(("ollama_chat/", "hosted_vllm/")):
            extra |= _self_hosted_options(override)
        return override, extra
    if model_id in CLOUD_MODELS:
        provider, litellm_model = CLOUD_MODELS[model_id]
        extra = {}
        if provider == "opencode_go":
            api_base = os.environ.get("OPENCODE_GO_API_BASE") or OPENCODE_GO_API_BASE
            extra["api_base"] = api_base
            if thread_id and _is_opencode_host(api_base):
                extra["extra_headers"] = _opencode_request_headers(thread_id)
        api_key = get_api_key(provider)
        if api_key:
            extra["api_key"] = api_key
        return litellm_model, extra
    return LOCAL_MODEL, _self_hosted_options(LOCAL_MODEL)


# Modeled on ChatGPT/Claude's "custom instructions" -- a short, fixed blurb
# about the user. Design doc 12.2: this must only change explanation
# depth/register, **never** which values get reported -- the guardrail
# sentence below says so explicitly so the model doesn't conflate "less
# experienced" with "give safer/different numbers."
_EXPERIENCE_LEVEL_PROMPTS = {
    "new": (
        "The user is new to computational materials science. Explain "
        "concepts and terminology in more depth, define jargon, and give "
        "more context and guidance than you would for an expert."
    ),
    "familiar": (
        "The user is familiar with computational materials workflows and "
        "knows the basics. Give practical, workflow-oriented help without "
        "over-explaining fundamentals."
    ),
    "advanced": (
        "The user is an advanced computational materials researcher. Be "
        "concise and expert-oriented -- skip basic explanations unless "
        "asked, and use technical terminology freely."
    ),
}

_EXPERIENCE_LEVEL_GUARDRAIL = (
    "This changes only how much you explain, never the values you report."
)

# With no experience level set, answers stay short: the level, when there
# is one, is the only thing that sets their length.
_NO_EXPERIENCE_LEVEL = "Answer briefly."


def _wrap_up_note(profile: AgentProfile) -> str:
    return (
        f"This turn has used its {profile.max_tool_calls_per_turn} tool calls: "
        "reply now, without calling a tool, with what is done and what is left."
    )


# Said instead when a wrap-up reply comes back with no text of its own.
def _budget_reached_reply(profile: AgentProfile) -> str:
    return (
        f"I stopped: this turn reached its limit of "
        f'{profile.max_tool_calls_per_turn} tool calls. Say "continue" to go on.'
    )


def system_message(
    profile: AgentProfile, experience_level: str | None, *, wrap_up: bool = False
) -> dict:
    """The system message `call_llm` sends first: the profile's prompt, then
    how much to explain for the user's experience level, then, once the turn
    has used its tool calls, the note asking the model to wrap up. One
    message, not two: some chat templates (vLLM serves HF ones) reject a
    system message that isn't the first."""
    level_prompt = _EXPERIENCE_LEVEL_PROMPTS.get(experience_level or "")
    pitch = (
        f"{level_prompt} {_EXPERIENCE_LEVEL_GUARDRAIL}"
        if level_prompt
        else _NO_EXPERIENCE_LEVEL
    )
    content = f"{profile.prompt}\n\n{pitch}"
    if wrap_up:
        content += f"\n\n{_wrap_up_note(profile)}"
    return {"role": "system", "content": content}


def turn_tool_calls(messages: list) -> int:
    """How many tool calls this turn has answered: tool messages after the
    last user message. A resume continues the same turn, so its calls count
    too."""
    count = 0
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            break
        if isinstance(message, ToolMessage):
            count += 1
    return count


def tool_status(name: str) -> dict:
    """The chat's one status line for a tool call (design doc 12.3), sent
    while that call runs, never its args or result. A typed dict: `server.py`
    turns it into an SSE `event: tool_status` frame, and it never enters
    `content`, so never the checkpointer. `tool` is for the frontend to map to
    a UI Tool; `label` is only for display. Sent per call, when it starts
    (#19): `call_tool` before each call runs, after any confirmation.
    """
    return {"type": "tool_status", "tool": name, "label": f"Calling {name}..."}


def _repair_orphaned_tool_calls(messages: list[dict]) -> list[dict]:
    """Patch over a real gap in `call_tool`'s confirmation interrupt (2026-09-16
    incident): an assistant message with `tool_calls` only reaches the
    checkpointer once `call_llm` returns, but the matching `tool` messages
    only land once `call_tool` finishes its whole loop and returns too --
    and a still-pending `interrupt()` (an unanswered confirmation card, or a
    second gated call in the same turn per this module's own docstring)
    means that never happens. If a plain new message arrives on that thread
    before it does -- the user types ahead instead of answering the card --
    LangGraph's own resume rule (`self.input is None or Command`, see
    `pregel/_loop.py::_first`) treats a plain dict input as a fresh run and
    discards the still-paused task, leaving those tool_calls permanently
    orphaned in `state["messages"]`. Every provider rejects that outright
    (`tool_use ids were found without tool_result blocks immediately
    after`), and since it's in the checkpointer it fails identically
    forever after. Repaired here, on the ephemeral list built for litellm
    each call, rather than written back to state -- cheap to redo every
    call, and it self-heals threads that are *already* corrupted in an
    existing checkpoint with no DB migration needed.
    """
    repaired: list[dict] = []
    i = 0
    while i < len(messages):
        message = messages[i]
        repaired.append(message)
        i += 1
        tool_calls = message.get("tool_calls")
        if message.get("role") != "assistant" or not tool_calls:
            continue
        expected_ids = [call["id"] for call in tool_calls]
        found_ids = set()
        while i < len(messages) and messages[i].get("role") == "tool":
            repaired.append(messages[i])
            found_ids.add(messages[i]["tool_call_id"])
            i += 1
        for call_id in expected_ids:
            if call_id in found_ids:
                continue
            repaired.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": json.dumps(
                        {
                            "error": (
                                "This tool call was interrupted before it "
                                "completed (e.g. a pending confirmation was "
                                "never answered) and its result was lost."
                            )
                        }
                    ),
                }
            )
    return repaired


@asynccontextmanager
async def open_checkpointer() -> AsyncIterator[AsyncSqliteSaver]:
    store.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    async with AsyncSqliteSaver.from_conn_string(str(store.DB_PATH)) as saver:
        await saver.setup()
        yield saver


def add_tool_call_delta(calls: list[dict[str, Any]], delta: Any) -> None:
    """Folds one streamed tool-call delta into `calls`, the turn's tool calls
    so far, in order. A call's `arguments` arrive split across deltas that
    share its `index`, to be concatenated; a delta with another id starts a
    new call even at the same index -- litellm's `ollama_chat` streams
    parallel calls whole, each with its own id, all at index 0, which keyed
    by index alone ran together into one call with invalid JSON arguments."""
    call = next((c for c in reversed(calls) if c["index"] == delta.index), None)
    if call is None or (delta.id and call["id"] and delta.id != call["id"]):
        call = {"index": delta.index, "id": None, "name": None, "arguments": ""}
        calls.append(call)
    if delta.id:
        call["id"] = delta.id
    if delta.function and delta.function.name:
        call["name"] = delta.function.name
    if delta.function and delta.function.arguments:
        call["arguments"] += delta.function.arguments


async def call_llm(state: MessagesState, config: RunnableConfig) -> dict:
    # litellm wants plain OpenAI-style dicts, not LangChain message objects --
    # passing BaseMessage instances through silently mangles the role (observed:
    # a HumanMessage arrived at Ollama tagged role="assistant").
    messages = _repair_orphaned_tool_calls(
        convert_to_openai_messages(state["messages"])
    )
    configurable = config.get("configurable", {})
    profile = current_profile()
    # Past the turn's tool calls, the model is asked to wrap up. Its tools are
    # still sent: Anthropic refuses a history with tool calls but no tools.
    wrap_up = turn_tool_calls(state["messages"]) >= profile.max_tool_calls_per_turn
    # Built fresh every call, never written into `state["messages"]` -- the
    # experience level is a live preference (design doc 12.2), not
    # conversation content or provenance, so it doesn't belong in the
    # checkpointer's history and can change immediately if the user changes
    # the setting mid-chat; and a reworded prompt reaches old chats too.
    messages = [
        system_message(profile, configurable.get("experience_level"), wrap_up=wrap_up),
        *messages,
    ]
    model_id = configurable.get("model_id")
    model, extra = resolve_model(model_id, thread_id=configurable.get("thread_id"))
    writer = get_stream_writer()
    content = ""
    tool_calls_acc: list[dict[str, Any]] = []
    response = await litellm.acompletion(
        model=model,
        messages=messages,
        tools=profile.tool_schemas(),
        stream=True,
        **extra,
    )
    async for chunk in response:
        delta = chunk.choices[0].delta
        if delta.content:
            content += delta.content
            writer(delta.content)
        for tool_call in delta.tool_calls or []:
            add_tool_call_delta(tool_calls_acc, tool_call)

    if wrap_up:
        # A wrap-up reply ends the turn whatever it asks for.
        if not content:
            content = _budget_reached_reply(profile)
            writer(content)
        return {"messages": [{"role": "assistant", "content": content}]}
    if not tool_calls_acc:
        return {"messages": [{"role": "assistant", "content": content}]}

    tool_calls = [
        {
            "id": slot["id"],
            "type": "function",
            "function": {"name": slot["name"], "arguments": slot["arguments"]},
        }
        for slot in tool_calls_acc
    ]
    return {
        "messages": [
            {"role": "assistant", "content": content, "tool_calls": tool_calls}
        ]
    }


def _unanswered_tool_calls(state: MessagesState) -> list[dict]:
    """The most recent AIMessage's tool calls that don't have a matching
    ToolMessage in state yet, in order. Scans backward for the nearest
    AIMessage rather than assuming `state["messages"][-1]` is it -- once
    `call_tool` starts appending ToolMessages one at a time (c7bfc57), the
    tool-calling AIMessage is no longer the last element."""
    messages = state["messages"]
    for i in range(len(messages) - 1, -1, -1):
        msg = messages[i]
        if isinstance(msg, AIMessage):
            answered_ids = {
                m.tool_call_id for m in messages[i + 1 :] if isinstance(m, ToolMessage)
            }
            return [call for call in msg.tool_calls if call["id"] not in answered_ids]
    return []


def _find_next_tool_call(state: MessagesState) -> dict | None:
    """The most recent AIMessage's first unanswered tool call, or None if
    every call on it is already answered."""
    unanswered = _unanswered_tool_calls(state)
    return unanswered[0] if unanswered else None


def _tool_message(
    state: MessagesState, call: dict, output: Any, file: dict | None = None
) -> dict:
    """The tool message answering `call` with `output`. Its `artifact` is
    checkpointed with the call but never sent to the model:
    - for a tool in ORIGIN_AUDITED_TOOLS (design doc 3.3's `relay`), the id
      of the user message the turn answers -- the thread's last user
      message, so a real one of this thread by construction; the model never
      supplies it;
    - `file`, a structure file the call added to the chat (`_chat_file`),
      which `chat_structures` lists without the model carrying its text."""
    message = {
        "role": "tool",
        "tool_call_id": call["id"],
        "content": json.dumps(output),
    }
    artifact = {}
    if call["name"] in ORIGIN_AUDITED_TOOLS:
        artifact["origin_message_id"] = next(
            (m.id for m in reversed(state["messages"]) if isinstance(m, HumanMessage)),
            None,
        )
    if file is not None:
        artifact["file"] = file
    if artifact:
        message["artifact"] = artifact
    return message


def _chat_file(output: Any) -> dict | None:
    """The structure file a tool's result adds to the chat
    (`{"filename", "content"}`), if it adds one: a MACE geometry
    optimisation's relaxed structure (#160)."""
    chat_file = getattr(output, "chat_file", None)
    return chat_file() if callable(chat_file) else None


def _tool_context(
    state: MessagesState, config: RunnableConfig, runtime: Runtime[AgentServices]
) -> ToolContext:
    """The chat a CONTEXT_TOOLS call works on, with the services
    `server.py` lends the run."""
    if runtime.context is None:
        raise RuntimeError("This tool runs only on the agent server.")
    return ToolContext(
        thread_id=config["configurable"]["thread_id"],
        messages=state["messages"],
        emit=get_stream_writer(),
        store=runtime.context.store,
        core=runtime.context.core,
    )


async def call_tool(
    state: MessagesState, config: RunnableConfig, runtime: Runtime[AgentServices]
) -> dict:
    """Dispatch exactly one tool call -- the first unanswered one on the
    most recent AIMessage (`_find_next_tool_call`) -- never the whole
    batch in one execution (see the module docstring's c7bfc57 note on why:
    LangGraph replays everything before an `interrupt()` on resume, so a
    Python loop handling several interrupt-gated calls in one execution
    re-runs earlier calls' real dispatch too, not just their status,
    every time a later call's interrupt resolves). `route_after_tool`
    loops control back here for the next unanswered call, or on to `llm`
    once none remain.

    `state["messages"][-1].tool_calls` is LangChain's own normalized shape
    (`{"name", "args", "id"}, args already JSON-decoded`) -- `add_messages`
    did that conversion when `call_llm`'s raw OpenAI-shaped dict landed in
    state, see `_create_message_from_message_type` in langchain_core.
    """
    call = _find_next_tool_call(state)
    if call is None:
        # route_after_tool only sends control here when there's an
        # unanswered call left -- this would mean the routing invariant
        # itself broke, not a normal runtime case.
        raise RuntimeError("tool node reached with no unanswered tool call")
    name = call["name"]
    writer = get_stream_writer()
    profile = current_profile()
    # Past the turn's tool calls, every call still unanswered gets an error
    # at once, in this one step, so the model wraps up (`call_llm`) instead
    # of going round again.
    if turn_tool_calls(state["messages"]) >= profile.max_tool_calls_per_turn:
        refused = {
            "error": (
                f"This turn's tool limit ({profile.max_tool_calls_per_turn}) is "
                "reached: reply with what is done and what is left."
            )
        }
        return {
            "messages": [
                _tool_message(state, unanswered, refused)
                for unanswered in _unanswered_tool_calls(state)
            ]
        }
    # A tool this deployment doesn't offer (MLIP Playground's on the shared
    # web deployment) is unknown here, whatever the model calls: no
    # confirmation card, no dispatch.
    if not profile.offers(name):
        output = {"error": f"Unknown tool: {name!r}"}
        writer(_tool_result_event(call, output))
        return {"messages": [_tool_message(state, call, output)]}
    if name in CONFIRMATION_REQUIRED_TOOLS:
        decision = interrupt(
            {
                "tool": name,
                "args": call["args"],
                "label": CONFIRMATION_LABELS[name](call["args"]),
            }
        )
        if not decision.get("approved"):
            output: Any = {"error": "User declined to run this calculation."}
            writer(_tool_result_event(call, output))
            return {"messages": [_tool_message(state, call, output)]}
    fn = TOOL_DISPATCH.get(name)
    if fn is None:
        output = {"error": f"Unknown tool: {name!r}"}
    else:
        # Past any confirmation interrupt, so this runs once per call even
        # though LangGraph replays the node on resume.
        writer(tool_status(name))
        try:
            if name in CONTEXT_TOOLS:
                output = await fn(_tool_context(state, config, runtime), **call["args"])
            else:
                output = await fn(**call["args"])
        except Exception as exc:  # noqa: BLE001
            # A failed lookup (bad formula, unknown source/entry_id, a
            # source's API erroring) is data the LLM should narrate to
            # the user, not a crashed graph run.
            output = {"error": str(exc)}
    # Panel gets the full result (design doc 12.3: the moment a tool
    # call lands, the right-side panel's matching fields update too,
    # over its own `event: tool_result` SSE frame) -- but the LLM's own
    # copy prefers `model_dump_for_llm()` when the tool defines one
    # (heavy visual/array fields like SVG plots trimmed out, since this
    # json.dumps() lands in the checkpointer's history forever, unlike
    # the panel's one-shot render).
    if hasattr(output, "model_dump_for_llm"):
        llm_output = output.model_dump_for_llm()
    else:
        llm_output = output.model_dump() if hasattr(output, "model_dump") else output
    writer(_tool_result_event(call, output))
    return {"messages": [_tool_message(state, call, llm_output, _chat_file(output))]}


def _tool_result_event(call: dict, output: Any) -> dict:
    """The browser's copy of a finished tool call: its full result, the
    arguments it ran with, so a panel can show what the chat did (design doc
    12.5, #140), the result's one-line summary when it has one (MLIP
    Playground's results, which the panel offers to discuss), and the
    structure file it added to the chat, if any (`_chat_file`)."""
    event = {
        "type": "tool_result",
        "tool": call["name"],
        "args": call["args"],
        "result": output.model_dump() if hasattr(output, "model_dump") else output,
    }
    summary = getattr(output, "summary", None)
    if callable(summary):
        event["summary"] = summary()
    file = _chat_file(output)
    if file is not None:
        event["file"] = file
    return event


def route_after_llm(state: MessagesState) -> str:
    last = state["messages"][-1]
    if getattr(last, "tool_calls", None):
        return "tool"
    return END


def route_after_tool(state: MessagesState) -> str:
    """Loop back to `tool` while the most recent AIMessage still has an
    unanswered tool call (c7bfc57 -- one call per `call_tool` execution, never
    the whole batch); once every call has a ToolMessage, hand control back
    to `llm` to see the full result set."""
    if _find_next_tool_call(state) is not None:
        return "tool"
    return "llm"


def build_graph(checkpointer: BaseCheckpointSaver | None = None) -> CompiledStateGraph:
    graph = StateGraph(MessagesState, context_schema=AgentServices)
    graph.add_node("llm", call_llm)
    graph.add_node("tool", call_tool)
    graph.add_edge(START, "llm")
    graph.add_conditional_edges("llm", route_after_llm, {"tool": "tool", END: END})
    graph.add_conditional_edges(
        "tool", route_after_tool, {"tool": "tool", "llm": "llm"}
    )
    return graph.compile(checkpointer=checkpointer)
