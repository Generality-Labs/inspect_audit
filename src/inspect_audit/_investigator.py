"""The investigator: a solver run in place of the benchmark's own, inside its sample.

Per sample it stages the item and the benchmark's source into the investigator's box,
binds the tools to this sample's live state -- their scorers, their boxes, the
recorded attempts at this item -- and runs a react agent with the checks in scope.
"""

import base64
import json
from collections.abc import Sequence
from copy import copy
from logging import getLogger
from typing import Any

import anyio.to_thread
from inspect_ai.agent import Agent, AgentState, AgentSubmit, as_solver, react, run
from inspect_ai.dataset import Sample
from inspect_ai.model import ChatMessage, ChatMessageUser, ContentImage, Model
from inspect_ai.scorer import Scorer
from inspect_ai.solver import Generate, Solver, TaskState, solver
from inspect_ai.tool import Tool, ToolDef, WebSearchProviders, bash, skill, web_search
from inspect_ai.util import cost_limit, sandbox, store_as

from . import prompts
from ._compose import INVESTIGATOR
from ._grade import grade_tool
from ._image import view_image
from ._logs import LogIndex, sliced_logs
from ._reset import reset_tool
from ._search import tavily_results
from ._source import SourceCopy
from ._verdicts import (
    LOG_SKILLS,
    SKILLS,
    SUPPORT_SKILLS,
    AssessmentUnits,
    BudgetCap,
    InvestigationItemSkill,
    record_verdict,
    submit_investigation,
)

INVESTIGATION_ROOT = "/audit"
logger = getLogger(__name__)
ITEM_PROMPT = (
    "Investigate this benchmark item. It is described in /audit/item.json in your box; "
    "the benchmark's source is under /audit/benchmark/."
)
NO_BOX = (
    " This benchmark gives the evaluated agent no box of its own, so there is no "
    "benchmark_bash and no reset: grade still runs its real grader."
)


async def _write_media(messages: Sequence[ChatMessage]) -> list[Any]:
    """The item's messages as text, images written into the investigator's box."""
    rendered: list[Any] = []
    count = 0
    for message in messages:
        if isinstance(message.content, str):
            rendered.append({"role": message.role, "content": message.content})
            continue
        parts: list[Any] = []
        for content in message.content:
            if isinstance(content, ContentImage) and content.image.startswith("data:"):
                header, _, payload = content.image.partition(",")
                extension = header.split("/")[-1].split(";")[0] or "png"
                path = f"{INVESTIGATION_ROOT}/media/{count}.{extension}"
                await sandbox(INVESTIGATOR).write_file(path, base64.b64decode(payload))
                parts.append({"image": path})
                count += 1
            elif isinstance(content, ContentImage):
                parts.append({"image": content.image})
            else:
                parts.append({"text": getattr(content, "text", str(content))})
        rendered.append({"role": message.role, "content": parts})
    return rendered


async def stage_item(
    state: TaskState,
    their_sample: Sample,
    source: SourceCopy | None,
    redact: Sequence[str],
) -> None:
    """Write the item and the benchmark's source into the investigator's box."""
    box = sandbox(INVESTIGATOR)
    item = {
        "sample_id": str(state.sample_id),
        "input": await _write_media(state.messages),
        "target": state.target.target,
        "choices": [c.value for c in state.choices] if state.choices else None,
        "metadata": {k: v for k, v in (state.metadata or {}).items() if k not in redact},
        "redacted_metadata_keys": sorted(set(redact) & set(state.metadata or {})),
        "files_in_their_box": sorted((their_sample.files or {}).keys()),
        "has_setup_script": their_sample.setup is not None,
        "assessment_ids": store_as(AssessmentUnits).ids,
        "benchmark_source": source.manifest() if source is not None else None,
    }
    await box.write_file(f"{INVESTIGATION_ROOT}/item.json", json.dumps(item, indent=2, default=str))
    if source is not None:
        from ._box import write_into

        await write_into(source.archive(), INVESTIGATION_ROOT, INVESTIGATOR)


def _bash(name: str, service: str | None, description: str, timeout: int) -> Tool:
    return ToolDef(
        bash(timeout=timeout, sandbox=service), name=name, description=description
    ).as_tool()


async def install_into_box(specs: list[str]) -> None:
    """Install the benchmark into the investigator's box; record, never fail, the outcome."""
    from ._box import install

    await install(specs, f"{INVESTIGATION_ROOT}/benchmark-install.json", service=INVESTIGATOR)


@solver
def investigator(
    *,
    checks: list[InvestigationItemSkill],
    their_scorers: list[Scorer],
    their_setup: list[Solver],
    their_samples: dict[str, Sample],
    benchmark_box: bool,
    index: LogIndex | None,
    source: SourceCopy | None,
    assessment_ids: dict[str, list[str]] | None = None,
    redact: Sequence[str] = (),
    confidential: bool = False,
    notes: str | None = None,
    paper: str | None = None,
    search: WebSearchProviders | None = None,
    model: Model | None = None,
    install: Sequence[str] = (),
    soft_cost_limit: float | None = None,
) -> Solver:
    """Investigate the sample this solver runs in, in place of the benchmark's solver.

    `install` are the pip specs its job installed the benchmark with: the same go into
    the investigator's own box, so it can import and run the benchmark's code there
    (FRICTION 74), with the outcome in /audit/benchmark-install.json.

    `soft_cost_limit` is this investigator's own budget in dollars: when it is spent the
    investigator is stopped and asked for its best estimate on every check, with a
    further `BUDGET_GRACE` of it to write them; the sample's scores then carry
    `budget_capped`. Its models must be priced in this process (`register_prices`).
    """
    granted = {name for check in checks for name in check.tools}
    skill_dirs = [
        str(path)
        for path in sorted(SKILLS.iterdir())
        if path.is_dir()
        and path.name in ({c.name for c in checks} | set(SUPPORT_SKILLS) | set(LOG_SKILLS))
    ]
    named = "\n".join(f"- `{c.name}`: {c.description}" for c in checks)
    system = prompts.INVESTIGATOR.format(
        items=named,
        logs=(
            "The recorded attempts at this item are in /audit/logs/, one Inspect log per "
            "recorded run (`.eval`, or `.json` for a run logged as JSON), holding the run's "
            "header and only this item's samples, exactly as recorded. Read them with "
            "Inspect's log API (the reading-logs skill): `read_eval_log_sample_summaries` "
            "to list them, `read_eval_log_sample(path, id=..., epoch=..., "
            "resolve_attachments=True)` for a whole transcript. "
            if index is not None
            else "No recorded attempts were supplied for this item, by design: there is no "
            "/audit/logs, and nothing about how models fared on it is available. Judge the "
            "item as written, from the benchmark's code and the item's own references, "
            "and do not spend effort looking for logs. "
        ),
        confidential=prompts.INVESTIGATION_CONFIDENTIAL.format(root=INVESTIGATION_ROOT)
        if confidential
        else "",
        notes=(prompts.INVESTIGATION_NOTES.format(notes=notes) if notes else "")
        + (
            "\n\nThe benchmark's paper is in /audit/paper/: read what it says the "
            "benchmark measures and how its grading is meant to work before calling "
            "anything a defect."
            if paper
            else ""
        ),
    )

    async def solve(state: TaskState, generate: Generate) -> TaskState:
        sample_id = str(state.sample_id)
        their_sample = their_samples[sample_id]
        their_messages = list(state.messages)
        store_as(AssessmentUnits).ids = list((assessment_ids or {}).get(sample_id) or [sample_id])
        await stage_item(state, their_sample, source, redact)
        if install:
            await install_into_box(list(install))
        if paper:
            from ._paper import paper_file

            # the URL is the solver's argument, not the bytes: its plan stays small and
            # the same on every attempt (FRICTION 42); paper_file caches the download
            try:
                name, data = await anyio.to_thread.run_sync(paper_file, paper)
                await sandbox(INVESTIGATOR).write_file(f"{INVESTIGATION_ROOT}/paper/{name}", data)
            except OSError as ex:
                logger.warning(f"could not stage the paper {paper}: {ex}")
        if index is not None:
            # this sample's recorded attempts, as ordinary .eval files the investigator
            # reads with Inspect's log API (see the reading-logs skill); its entries are
            # copied from the declared logs by range, never the whole logs
            # off the event loop: the sync log readers re-enter a running loop
            sliced = await anyio.to_thread.run_sync(sliced_logs, index, sample_id)
            for name, data in sliced.items():
                await sandbox(INVESTIGATOR).write_file(f"{INVESTIGATION_ROOT}/logs/{name}", data)

        tools: list[Tool] = [
            _bash(
                "investigator_bash",
                INVESTIGATOR,
                "Run bash in your own box (internet, /audit).",
                300,
            ),
            skill(skill_dirs),
            record_verdict(checks),
            view_image(INVESTIGATOR),
        ]
        if search is not None:
            # Tavily through Inspect shows only Tavily's own answer; list the results instead
            tools.append(
                tavily_results()
                if set(search) == {"tavily"} and search.get("tavily")
                else web_search(providers=search)
            )
        if their_scorers:
            tools.append(grade_tool(state, their_messages, their_scorers, index))
        if benchmark_box:
            tools.append(
                _bash(
                    "benchmark_bash",
                    None,
                    "Run bash in the benchmark's box, off the record. What you change persists.",
                    900,
                )
            )
            if "reset" in granted:
                tools.append(reset_tool(their_sample, their_setup, copy(state), generate))

        agent = react(
            name="investigator",
            description="Investigates one benchmark item and records a verdict per check.",
            prompt=system,
            tools=tools,
            model=model,
            submit=AgentSubmit(
                tool=submit_investigation(checks), name="submit", keep_in_messages=True
            ),
        )
        prompt = ITEM_PROMPT if benchmark_box else ITEM_PROMPT + NO_BOX
        if soft_cost_limit is None:
            state.messages = [ChatMessageUser(content=prompt)]
            return await as_solver(agent)(state, generate)
        prompt += BUDGET_NOTE.format(budget=soft_cost_limit)
        wrap_up = react(
            name="investigator",
            description="Records best-estimate verdicts once the budget is spent.",
            prompt=None,  # the conversation already carries the investigator's prompt
            tools=[record_verdict(checks)],
            model=model,
            submit=AgentSubmit(
                tool=submit_investigation(checks), name="submit", keep_in_messages=True
            ),
        )
        result = await within_budget(
            agent, wrap_up, [ChatMessageUser(content=prompt)], soft_cost_limit
        )
        state.messages = result.messages
        state.output = result.output
        return state

    return solve


# What the investigator may spend writing its best estimates, as a share of its budget.
BUDGET_GRACE = 0.25

BUDGET_NOTE = (
    "\n\nYour budget for this item is ${budget:.2f}. If you reach it you will be stopped "
    "and asked for your best estimate on every check, so record verdicts as you go."
)

BUDGET_REACHED = (
    "You have reached your ${budget:.2f} budget for this item: stop investigating. For "
    "every check, record your best-estimate verdict now with `record_verdict`, from the "
    "evidence you already have, and say in its explanation that the budget ended the "
    "investigation and what you would have checked next. Do not run new tools other than "
    "`record_verdict`; then call `submit`."
)


async def within_budget(
    agent: Agent, wrap_up: Agent, messages: list[ChatMessage], budget: float
) -> AgentState:
    """Run `agent` under a `budget` in dollars; past it, `wrap_up` writes best estimates.

    Only a cost limit of ours is caught here: the sample's own limits still end it.
    """
    state, exceeded = await run(agent, messages, limits=[cost_limit(budget)])
    if exceeded is None:
        return state
    store_as(BudgetCap).capped = True
    logger.info(f"investigator reached its ${budget:.2f} budget; asking for best estimates")
    state.messages.append(ChatMessageUser(content=BUDGET_REACHED.format(budget=budget)))
    final, _ = await run(wrap_up, state, limits=[cost_limit(budget * BUDGET_GRACE)])
    return final
