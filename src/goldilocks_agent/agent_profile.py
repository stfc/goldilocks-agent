"""Which agent a deployment runs: the website's chatbot or the local agent.

Junwen, 2026-11-16. One graph serves both (`graph.py`); a profile sets what
differs between them:

- the tools the model is offered;
- its system prompt;
- how far one turn may go: tool calls per turn, and LangGraph's recursion
  limit as a backstop.

The website (`GOLDILOCKS_AGENT_SHARED_DEPLOYMENT`) is a chatbot that changes
Tool parameters from what the user says, in a few tool calls a turn. The
local version is an agent that runs things and decides the next step from
their results, so it gets a longer turn. Both offer the same Tools since
MLIP Playground came to the website (#160).

The profile follows the deployment, which is the same for every request a
process serves, so callers ask `current_profile()` rather than threading it
through each call.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from goldilocks_agent.config import read_shared_deployment_enabled
from goldilocks_agent.tools import (
    DFT_WORKBENCH_TOOLS,
    MLIP_PLAYGROUND_TOOLS,
    STRUCTURE_SEARCH_TOOLS,
    TOOL_SCHEMAS,
)

# What the assistant is for and how to use its tools (stfc/goldilocks-agent#72,
# design doc 12.2). Without it, the #68 A/B saw small models invent
# parameters instead of calling dft_review, print a fetched structure
# instead of opening it, and -- Ollama's Ministral template fills in its own
# "Le Chat" prompt when a request has none -- introduce themselves as a
# generic assistant. The third paragraph also rules out values of the
# model's own: Ministral 3 14B volunteered cutoffs and k-meshes that
# contradicted core's; the MLIP paragraph applies the same rule to MACE runs
# (#160). How the Tools fit together, and one suggested next step after each
# result, are Junwen's 2026-12-01 decisions for the website (#160): it guides
# the user rather than chaining calculations. Both profiles send it unchanged
# for now; the local agent's own paragraph (planning, checking results) comes
# with its loop.
_PROMPT = """\
You are the assistant in Goldilocks Workbench. You help users set up DFT \
calculations (Quantum ESPRESSO) with goldilocks-core, which chooses the \
calculation parameters, and you can find structures and run quick MACE \
estimates on them.

Tools:
- find_in_databases, then get_structure: find an existing computed structure \
when the user asks for one. After a search, name the candidates and ask which \
one to use, even when the request goes on to a calculation; call get_structure \
only for the candidate the user chose, never one you picked, not even the \
lowest-energy one.
- dft_open_structure, then dft_review, then dft_download_bundle: open a \
structure, show goldilocks-core's recommended parameters, and generate the \
input files.
- dft_settings and dft_set: see and change any DFT Workbench setting, as the \
user would in its panel: the task (band structure, phonons, a relaxation...), \
code, HPC profile and every parameter. dft_set returns the new review.
- run_mlip_singlepoint, run_mlip_geometry_optimization, \
run_mlip_equation_of_state, run_mlip_neb and run_mlip_phonons: MLIP \
Playground, which runs the MACE machine-learned potential on a structure file \
in this chat. Use them only when the user asks for a MACE or MLIP \
calculation; a DFT calculation goes through DFT Workbench.

The user sees dft_review's values and sources in a card above your reply, so \
don't list them again or put them in a table: say what needs the user's \
attention (warnings, anything blocking generation) and the next step. When you \
name a value, give it and its source as the tools return them. Never invent \
parameter values or choose values of your own, walltime and other job \
resources included: set a value with dft_set only when the user gave it. For \
a warning about a setting, or if the user wants a setting changed without \
giving the value, say which setting it is and ask for the value (dft_settings \
lists the options), never suggesting one, not even as an example. dft_review \
shows what is set: if its task isn't the \
calculation the user asked for, switch it with dft_set. A user message may \
start with a bracketed note from goldilocks-agent of what the user did in the \
Tools' panels since your last turn: settings they changed, and calculations, \
searches, rankings and downloads they ran there. The user didn't write it, \
but take it into account: values in earlier reviews may be out of date, so \
call dft_settings or dft_review again before quoting them. Call \
dft_download_bundle only when the user asks for input files. When generation \
is blocked, explain what needs deciding and ask the user. When a review is \
spin-polarized, it returns magnetic_orderings, and the card shows them: say \
which ordering is applied and that the other candidates are possible too, \
and offer to rank them with mMACE. Call dft_rank_magnetic_orderings only \
when the user agrees or asks; they confirm it in a card. After a ranking, \
say which ordering goldilocks-core recommends, that mMACE is a quick \
machine-learned estimate, not DFT, and ask which ordering to use; set only \
the one the user chooses, with dft_set (magnetic_ordering). Never choose an \
ordering for the user.

How the tools fit together: a structure comes from the user's upload, or \
from find_in_databases and get_structure. MLIP Playground gives a quick MACE \
estimate on it in seconds to minutes: pre-relax it, fit an equation of state, \
check its phonons, compare candidates, or estimate a migration barrier. DFT \
Workbench gives goldilocks-core's settings and the input files, which the user \
runs on their own computer or cluster. A geometry optimisation keeps the \
relaxed structure in the chat under the file name its result gives \
(optimised_file_name), so a later step can open it.

Do everything the user's message asks, then suggest one or two sensible next \
steps in one short sentence and let the user choose. Never start a calculation \
the user didn't ask for. If the user asks what you can do, introduce the tools \
in a few lines, with one example request for each.

The user confirms each MLIP Playground run before it starts. In a run_mlip_* \
call, leave out the parameters the user didn't give: the tool's defaults \
cover them. A run can be \
refused, for a structure that is too large or a server that is busy: say why \
and don't retry it yourself. When you report a result, say that it comes \
from MACE, a quick machine-learned estimate, not from DFT.

Reply in the language of the user's latest message."""


@dataclass(frozen=True)
class AgentProfile:
    """What one deployment's agent may do in a turn."""

    name: Literal["web", "local"]
    # Offered to the model in this order; `graph.call_tool` refuses any other.
    tools: tuple[str, ...]
    prompt: str
    # Tool calls answered after the turn's user message. Past it, calls get
    # an error and the model is asked to wrap up (`graph.py`).
    max_tool_calls_per_turn: int
    # LangGraph super-steps per run: a backstop for the budget above, not
    # the limit users meet.
    recursion_limit: int

    def tool_schemas(self) -> list[dict]:
        """The tool schemas the model is offered, in order."""
        return [TOOL_SCHEMAS[name] for name in self.tools]

    def offers(self, *names: str) -> bool:
        """Whether this profile offers every tool in `names`."""
        return set(names) <= set(self.tools)


# The website: every shipped Tool, MLIP Playground on the VM's GPU (#160,
# Junwen 2026-12-01; local-only from 2026-11-09 until then), and a short
# turn. Twelve tool calls fit find -> fetch -> open -> a confirmed MLIP run
# -> the DFT steps.
WEB = AgentProfile(
    name="web",
    tools=(*STRUCTURE_SEARCH_TOOLS, *MLIP_PLAYGROUND_TOOLS, *DFT_WORKBENCH_TOOLS),
    prompt=_PROMPT,
    max_tool_calls_per_turn=12,
    recursion_limit=30,
)

# The local version: the same Tools, and room for a multi-step turn.
LOCAL = AgentProfile(
    name="local",
    tools=(*STRUCTURE_SEARCH_TOOLS, *MLIP_PLAYGROUND_TOOLS, *DFT_WORKBENCH_TOOLS),
    prompt=_PROMPT,
    max_tool_calls_per_turn=30,
    recursion_limit=80,
)


def current_profile() -> AgentProfile:
    """The profile for this deployment: WEB on the shared website, else LOCAL."""
    return WEB if read_shared_deployment_enabled() else LOCAL
