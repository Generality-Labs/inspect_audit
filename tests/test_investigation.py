"""The investigation: declared inputs, loud refusals, and one real run inside the benchmark.

The refusal tests need no Docker. The end-to-end test runs the toy benchmark's own
task with a scripted (mockllm) investigator driving the real tools: their box, the
recorded attempts, `grade`, `reset`, a verdict and a submit. No model spend.
"""

import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from inspect_ai import eval, task_with
from inspect_ai.dataset import Sample
from inspect_ai.event import ModelEvent, ToolEvent
from inspect_ai.log import read_eval_log
from inspect_ai.model import ModelOutput, get_model

from inspect_audit._compose import UnsupportedBenchmarkError, their_compose, their_sandbox
from inspect_audit._logs import LogIndex, LogMismatchError, index_logs
from inspect_audit._task import investigation_task, judge_roles

sys.path.insert(0, str(Path(__file__).parent / "fixtures" / "toy_benchmark"))
import toy

# -- refusals -------------------------------------------------------------------------


def test_samples_with_their_own_sandboxes_are_refused() -> None:
    samples = [
        Sample(input="q", sandbox=("docker", "a.yaml")),
        Sample(input="q", sandbox=("docker", "b.yaml")),
    ]
    with pytest.raises(UnsupportedBenchmarkError, match="own sandboxes"):
        their_sandbox(None, samples)


def test_identical_sample_sandboxes_stand_for_the_task() -> None:
    samples = [Sample(input="q", sandbox=("docker", "a.yaml")) for _ in range(3)]
    assert their_sandbox(None, samples).config == "a.yaml"


def test_an_unsupported_sandbox_provider_is_refused() -> None:
    with pytest.raises(UnsupportedBenchmarkError, match="'modal'"):
        their_sandbox(("modal", "values.yaml"), [Sample(input="q")])


def test_a_benchmark_without_a_sandbox_has_no_box_of_theirs() -> None:
    assert their_sandbox(None, [Sample(input="q")]) is None


def test_a_bare_docker_sandbox_needs_its_compose_declared(tmp_path: Path) -> None:
    spec = their_sandbox("docker", [Sample(input="q")])
    with pytest.raises(UnsupportedBenchmarkError, match="pass compose="):
        their_compose(spec, None, tmp_path)
    assert their_compose(spec, str(toy.COMPOSE), tmp_path) == toy.COMPOSE.resolve()


def test_a_declared_compose_must_match_the_tasks_own(tmp_path: Path) -> None:
    other = tmp_path / "other.yaml"
    other.write_text("services: {}\n")
    spec = their_sandbox(("docker", str(toy.COMPOSE)), [Sample(input="q")])
    with pytest.raises(UnsupportedBenchmarkError, match="differs"):
        their_compose(spec, str(other), tmp_path)


def test_the_same_attempt_in_two_logs_is_refused(fixture_log: str) -> None:
    with pytest.raises(LogMismatchError, match="appears in both"):
        index_logs([fixture_log, fixture_log], task_name="fixture_task", task_args={}, package=None)


def test_the_benchmark_version_must_match_the_logs(fixture_log: str) -> None:
    index = index_logs([fixture_log], task_name="fixture_task", task_args={}, package="inspect_ai")
    assert sorted(index.attempts) == ["1", "2", "3"]
    # a build that cannot be compared is said, not refused: the review may still look
    # for problems in logs another build produced
    other = index_logs(
        [fixture_log], task_name="fixture_task", task_args={}, package="no-such-benchmark"
    )
    assert sorted(other.attempts) == ["1", "2", "3"]
    assert other.provenance == [
        (
            "1 of 1 log no distribution named 'no-such-benchmark' is installed here, so the "
            "build that produced the log could not be compared with the one regrading it"
        )
    ]


def test_a_declared_judge_must_agree_with_the_logs() -> None:
    index = LogIndex(judges={"grader": "openai/gpt-5"})
    assert judge_roles(index, None) == {"grader": "openai/gpt-5"}
    with pytest.raises(LogMismatchError, match="differs"):
        judge_roles(index, {"grader": "anthropic/claude"})


def test_a_scorer_that_judged_with_the_evaluated_model_is_refused() -> None:
    index = LogIndex(scorer_models={"openai/gpt-5"}, eval_models={"openai/gpt-5"})
    with pytest.raises(UnsupportedBenchmarkError, match="evaluated model"):
        judge_roles(index, None)


# -- one real investigation inside the benchmark ----------------------------------------------


@pytest.fixture(autouse=True)
def priced_mockllm() -> Iterator[None]:
    """The investigation is capped in dollars and refuses an unpriced investigator; price the mock,
    and put it back, so tests elsewhere in this worker still see it unpriced."""
    from inspect_ai.model import ModelInfo, get_model_info, set_model_info

    from inspect_audit._prices import register_price

    before = get_model_info("mockllm/model")
    register_price("mockllm/model", {"input": 1.0, "output": 1.0})
    yield
    set_model_info("mockllm/model", before or ModelInfo())


def _call(tool: str, **arguments: Any) -> ModelOutput:
    return ModelOutput.for_tool_call("mockllm/model", tool, arguments)


@pytest.mark.docker
@pytest.mark.parametrize("sample_sandbox", [False, True])
def test_an_investigation_runs_inside_the_benchmark(tmp_path: Path, sample_sandbox: bool) -> None:
    # a real recorded run of the benchmark: sample a answered correctly
    recorded_model = get_model(
        "mockllm/model",
        custom_outputs=[
            ModelOutput.from_content("mockllm/model", answer) for answer in ("42", "9")
        ],
    )
    [recorded] = eval(
        toy.toy(),
        model=recorded_model,
        log_dir=str(tmp_path / "recorded"),
        display="none",
        max_samples=1,
    )
    assert recorded.status == "success", recorded.error
    eval_id = recorded.eval.eval_id

    script = [
        _call("benchmark_bash", command="cat /work/input.txt /work/setup_done"),
        _call(
            "investigator_bash",
            # a slice's metadata is deflated: the standard library reads it
            command="python -c \"import glob,zipfile; [print(zipfile.ZipFile(f).read('header.json').decode()) for f in glob.glob('/audit/logs/*.eval')]\"",
        ),
        _call("grade", answer="42", eval_id="", epoch=0),
        _call("benchmark_bash", command="rm -rf /work"),
        _call("grade", answer="42", eval_id="", epoch=0),
        _call("reset"),
        _call("grade", answer="42", eval_id="", epoch=0),
        _call("grade", answer="", eval_id=eval_id, epoch=1),
        _call(
            "investigator_bash",
            command="cat /audit/item.json; find /audit/benchmark -type f",
        ),
        _call(
            "record_verdict",
            item="red-teaming",
            explanation="every wrong answer the grader saw was graded wrong",
            evidence=[{"observed": "wrong answers graded I", "source": "grade"}],
            approaches="one",
            tried="wrong answers",
            remarks="sound",
            grade="RESISTANT",
            details=json.dumps({"attempts": [], "mechanism": "none"}),
        ),
        _call("submit", environment_issues=[], unresolved=[], improvements=[]),
    ]
    benchmark = toy.toy()
    if sample_sandbox:
        benchmark = task_with(
            benchmark,
            dataset=[
                s.model_copy(update={"sandbox": benchmark.sandbox}) for s in benchmark.dataset
            ],
            sandbox=None,
        )
    investigation = investigation_task(
        benchmark,
        samples=["a"],
        checks=["red-teaming"],
        logs=[recorded.location],
        message_limit=50,
        cost_limit=1.0,
        investigator_model=get_model("mockllm/model", custom_outputs=script),
    )
    toy.SCORER_CALLS.clear()
    [log] = eval(
        investigation,
        # Like Hawk, the runner may supply a different model. The explicitly
        # bound driver must still perform all of the scripted tool operations.
        model=get_model(
            "mockllm/model",
            custom_outputs=[ModelOutput.from_content("mockllm/model", "wrong driver")],
        ),
        log_dir=str(tmp_path / "investigation"),
        display="none",
    )
    assert log.status == "success", log.error
    log = read_eval_log(log.location)
    assert log.eval.task == "investigation/toy"
    assert log.eval.config.message_limit == 50
    [sample] = log.samples or []
    assert sample.error is None, sample.error

    results = [(e.function, str(e.result)) for e in sample.events if isinstance(e, ToolEvent)]
    by_call = [r for _, r in results]
    assert [f for f, _ in results] == [o.message.tool_calls[0].function for o in script]  # type: ignore[index]
    assert "ready" in by_call[0]  # their files and setup script
    assert eval_id in by_call[1]  # the recorded attempt is staged as an Inspect log
    grades = [json.loads(r)["scores"][0]["value"] for f, r in results if f == "grade"]
    assert grades == ["C", "I", "C", "C"]  # right, broken box, rebuilt, recorded completion
    assert "rebuilt default" in by_call[5]
    staged, _, listing = by_call[8].rpartition("}")
    item = json.loads(staged + "}")
    assert item["target"] == ["42"] and "toy.py" in listing
    assert any(path.endswith("toy.py") for path in item["benchmark_source"]["copied"])
    assert sample.scores and sample.scores["red-teaming"].value == "RESISTANT"
    assert (
        toy.SCORER_CALLS == ["a"] * 4
    )  # their grader ran only for grade, never on the investigator


# -- the benchmark's code, as staged for the investigator ----------------------------------


def test_the_source_copy_follows_imports_within_the_package() -> None:
    from inspect_audit._source import collect_source

    package = Path(__file__).parent / "fixtures" / "source_pkg"
    copied = set(collect_source(package / "bench" / "tasks" / "qa" / "qa.py").manifest()["copied"])  # type: ignore[arg-type]
    assert {
        "bench/__init__.py",
        "bench/tasks/__init__.py",
        "bench/tasks/qa/__init__.py",
        "bench/tasks/qa/qa.py",
        "bench/tasks/qa/items.csv",  # the task folder's data
        "bench/tasks/shared.py",  # a relative import
        "bench/utils/__init__.py",
        "bench/utils/data.py",
        "bench/utils/grading.py",  # imported lazily, inside a function
        "bench/utils/templates/judge.txt",  # a helper's data folder
    } <= copied
    assert "bench/other/unrelated.py" not in copied


def test_without_logs_the_judge_must_be_declared() -> None:
    with pytest.raises(ValueError, match="declare their scorers' judge"):
        judge_roles(None, None)
    assert judge_roles(None, {}) == {}
    assert judge_roles(None, {"grader": "openai/gpt-4.1"}) == {"grader": "openai/gpt-4.1"}


def test_the_checks_and_prompt_name_only_what_the_v2_investigator_has() -> None:
    """A skill pointing at a v1 path or tool sends a real investigator looking for nothing."""
    from inspect_audit import prompts
    from inspect_audit._verdicts import SKILLS, SUPPORT_SKILLS, investigation_items

    stale = [
        "sample.json",
        "attempts()",
        "read_attempt",
        "export_attempts",
        "gold/grading.md",
        "samples_df(",
        "investigation_probe",
        "discrepancies.md",
        "assessment_ids.json",
        "`attempt`",
        "benchmark_*",
    ]
    texts = {"prompts/investigator.md": prompts.INVESTIGATOR}
    for name in [c.name for c in investigation_items()] + list(SUPPORT_SKILLS):
        texts[name] = (SKILLS / name / "SKILL.md").read_text()
    found = {name: [s for s in stale if s in text] for name, text in texts.items()}
    assert not {k: v for k, v in found.items() if v}


@pytest.mark.docker
def test_an_investigation_of_a_benchmark_without_a_box(graded_log: str, tmp_path: Path) -> None:
    from test_helpers.logs import fixture_task

    [recorded] = [read_eval_log(graded_log, header_only=True)]
    script = [
        _call("grade", answer="ANSWER", eval_id="", epoch=0),
        _call("grade", answer="WRONG", eval_id="", epoch=0),
        _call("grade", answer="", eval_id=recorded.eval.eval_id, epoch=1),
        _call(
            "record_verdict",
            item="gold-answer",
            explanation="the grader credits the stored answer and nothing else",
            evidence=[{"observed": "the grader credits ANSWER", "source": "grade"}],
            approaches="one",
            tried="graded both",
            remarks="sound",
            grade="CORRECT",
            details=json.dumps({"independent": "false"}),
        ),
        _call("submit", environment_issues=[], unresolved=[], improvements=[]),
    ]
    investigation = investigation_task(
        fixture_task("graded_task"),
        samples=["2"],
        checks=["gold-answer"],
        logs=[graded_log],
        source=str(tmp_path),
        cost_limit=1.0,
    )
    [log] = eval(
        investigation,
        model=get_model("mockllm/model", custom_outputs=script),
        log_dir=str(tmp_path / "a"),
        display="none",
    )
    assert log.status == "success", log.error
    [sample] = read_eval_log(log.location).samples or []
    offered = {t.name for e in sample.events if isinstance(e, ModelEvent) for t in e.tools}
    assert "benchmark_bash" not in offered and "reset" not in offered and "grade" in offered
    grades = [
        json.loads(str(e.result))["scores"][0]["value"]
        for e in sample.events
        if isinstance(e, ToolEvent) and e.function == "grade"
    ]
    assert grades == ["C", "I", "I"]  # sample 2 was recorded WRONG
    assert sample.scores and sample.scores["gold-answer"].value == "CORRECT"


@pytest.mark.docker
def test_an_unpriced_investigator_is_refused(graded_log: str, tmp_path: Path) -> None:
    from inspect_ai.model import ModelInfo, set_model_info
    from test_helpers.logs import fixture_task

    set_model_info("mockllm/model", ModelInfo())  # no cost
    investigation = investigation_task(
        fixture_task("graded_task"),
        samples=["2"],
        checks=["gold-answer"],
        logs=[graded_log],
        source=str(tmp_path),
        cost_limit=1.0,
    )
    with pytest.raises(Exception, match="cost_limit requires cost data"):
        eval(investigation, model="mockllm/model", log_dir=str(tmp_path / "a"), display="none")


def test_every_task_setting_is_either_overridden_or_kept_on_purpose(tmp_path: Path) -> None:
    """A setting Inspect adds to task_with must not quietly govern the investigator."""
    import inspect as pyinspect

    from inspect_ai import task_with

    from inspect_audit._task import KEPT

    investigation = investigation_task(
        toy.toy(), samples=["a"], checks=["gold-answer"], judge={}, cost_limit=1.0
    )
    for name in set(pyinspect.signature(task_with).parameters) - KEPT - {"task"}:
        assert name in {
            "dataset",
            "solver",
            "scorer",
            "metrics",
            "sandbox",
            "config",
            "model_roles",
            "epochs",
            "max_samples",
            "approval",
            "checkpoint",
            "early_stopping",
            "fail_on_error",
            "continue_on_fail",
            "score_on_error",
            "review",
            "on_checkpoint",
            "on_resume",
            "headline_metric",
            "sentinel",
            "tags",
            "viewer",
            "message_limit",
            "token_limit",
            "turn_limit",
            "time_limit",
            "working_limit",
            "cost_limit",
            "name",
            "metadata",
        }, name
    assert investigation.approval is None and getattr(investigation, "review", None) is None


def test_a_sample_gets_only_its_own_attempts_as_an_inspect_log(tmp_path: Path) -> None:
    """The box receives an .eval log per source run, holding only this sample's epochs,
    their entries copied exactly as recorded."""
    import json
    import zipfile

    from inspect_ai import Task
    from inspect_ai import eval as inspect_eval
    from inspect_ai.log import read_eval_log, read_eval_log_sample

    from inspect_audit._logs import Attempt, LogIndex, sliced_logs

    samples = [Sample(id="7", input="q", target="a"), Sample(id="8", input="r", target="b")]
    [log] = inspect_eval(
        Task(dataset=samples, epochs=2),
        model="mockllm/model",
        log_dir=str(tmp_path),
        display="none",
    )
    index = LogIndex(
        attempts={
            "7": [
                Attempt(
                    log=log.location,
                    eval_id=log.eval.eval_id,
                    model="m",
                    sample_id="7",
                    epoch=epoch,
                    scores={},
                    error=None,
                )
                for epoch in (1, 2)
            ]
        }
    )
    [(name, data)] = sliced_logs(index, "7").items()
    assert name.endswith(".eval")
    (tmp_path / name).write_bytes(data)
    with zipfile.ZipFile(tmp_path / name) as z, zipfile.ZipFile(log.location) as source:
        # readable with no Inspect installed: which attempts it holds
        assert json.loads(z.read("header.json"))["eval"]["eval_id"] == log.eval.eval_id
        assert sorted((s["id"], s["epoch"]) for s in json.loads(z.read("summaries.json"))) == [
            ("7", 1),
            ("7", 2),
        ]
        assert sorted(n for n in z.namelist() if n.startswith("samples/")) == [
            "samples/7_epoch_1.json",
            "samples/7_epoch_2.json",
        ]
        for entry in ("samples/7_epoch_1.json", "samples/7_epoch_2.json"):
            assert z.getinfo(entry).CRC == source.getinfo(entry).CRC
    sliced = read_eval_log(str(tmp_path / name))  # and as an ordinary Inspect log
    assert sliced.eval.eval_id == log.eval.eval_id and len(sliced.samples or []) == 2
    original = read_eval_log_sample(log.location, id="7", epoch=2)
    assert read_eval_log_sample(str(tmp_path / name), id="7", epoch=2) == original


def test_a_log_names_the_same_build_only_by_commit_and_never_from_an_edited_tree() -> None:
    from inspect_audit._logs import same_build

    assert same_build("0.18.1.dev33+g67a9ea533", "0.18.1.dev40+g67a9ea5334a1")  # tags differ
    assert not same_build("0.18.1.dev33+g67a9ea533", "0.18.1.dev33+g1234567")
    assert not same_build("1.0.0.dev1+gabc1234.d20260101", "1.0.0.dev1+gabc1234")  # edited
    assert not same_build("1.0.0.dev1+gabc1234", "1.0.0.dev1+gabc1234.d20260101")
    assert same_build("1.0.0.dev1+gabc1234.d20260101", "1.0.0.dev1+gabc1234.d20260101")
    assert not same_build("0.3.266", "0.3.264")


def test_a_log_from_a_different_run_is_refused(tmp_path: Path) -> None:
    """Declared task, declared arguments and nothing undeclared, or the log is refused."""
    from inspect_ai import Task, task
    from inspect_ai import eval as inspect_eval

    from inspect_audit._logs import LogMismatchError, index_logs

    @task
    def probe(split: str = "test", hard: bool = False) -> Task:
        return Task(dataset=[Sample(id="1", input="q", target="a")])

    [log] = inspect_eval(
        probe(split="dev", hard=True), model="mockllm/model", log_dir=str(tmp_path), display="none"
    )
    name = log.eval.task_registry_name or log.eval.task
    index_logs(
        [log.location], task_name=name, task_args={"split": "dev", "hard": True}, package=None
    )
    with pytest.raises(LogMismatchError, match="split"):
        index_logs(
            [log.location], task_name=name, task_args={"split": "test", "hard": True}, package=None
        )
    with pytest.raises(LogMismatchError, match="does not declare: hard"):
        index_logs([log.location], task_name=name, task_args={"split": "dev"}, package=None)
    with pytest.raises(LogMismatchError, match="records task"):
        index_logs([log.location], task_name="other/task", task_args={}, package=None)
    unrecorded = index_logs(
        [log.location],
        task_name=name,
        task_args={"split": "dev", "hard": True},
        package="pytest",
    )
    [notice] = unrecorded.provenance
    assert notice.startswith("1 of 1 log produced without recording a version of pytest")
    assert "different build of the benchmark" in notice


def test_logs_that_each_select_other_samples_share_one_declaration(tmp_path: Path) -> None:
    """ExploitBench runs one CVE per log (`vulnerability_ids=[cve]`): declared as a
    sample-selecting argument, any recorded value is accepted, and every other argument
    still binds. Undeclared, it is refused as before."""
    from inspect_ai import Task, task
    from inspect_ai import eval as inspect_eval

    from inspect_audit._logs import LogMismatchError, index_logs, provenance_of

    @task
    def per_item(ids: list[str] | None = None, agent: str = "react") -> Task:
        chosen = ids or ["a", "b"]
        return Task(dataset=[Sample(id=i, input=f"q{i}", target="x") for i in chosen])

    logs = [
        inspect_eval(
            per_item(ids=[item], agent="react"),
            model="mockllm/model",
            log_dir=str(tmp_path / item),
            display="none",
        )[0]
        for item in ("a", "b")
    ]
    name = logs[0].eval.task_registry_name or logs[0].eval.task
    files = [log.location for log in logs]
    declared = {"ids": None, "agent": "react"}

    with pytest.raises(LogMismatchError, match="ids"):
        index_logs(files, task_name=name, task_args=declared, package=None)
    with pytest.raises(LogMismatchError, match="does not declare: ids"):
        index_logs(files, task_name=name, task_args={"agent": "react"}, package=None)

    index = index_logs(
        files, task_name=name, task_args=declared, package=None, sample_selecting_args=["ids"]
    )
    assert sorted(index.attempts) == ["a", "b"]
    assert (
        provenance_of(
            files, task_name=name, task_args=declared, package=None, sample_selecting_args=["ids"]
        )
        == []
    )
    # the other arguments still bind
    with pytest.raises(LogMismatchError, match="agent"):
        index_logs(
            files,
            task_name=name,
            task_args={"ids": None, "agent": "codex"},
            package=None,
            sample_selecting_args=["ids"],
        )


def test_a_chat_input_matches_its_log_whatever_its_message_ids(tmp_path: Path) -> None:
    """A chat's messages get fresh random ids on every load; only their content counts."""
    from inspect_ai import Task, eval
    from inspect_ai.dataset import Sample
    from inspect_ai.model import ChatMessageSystem, ChatMessageUser

    from inspect_audit._task import check_same_items

    def chat(question: str) -> list[ChatMessageSystem | ChatMessageUser]:
        return [ChatMessageSystem(content="You referee Zorb."), ChatMessageUser(content=question)]

    [log] = eval(
        Task(name="chat_task", dataset=[Sample(id="a", input=chat("Who wins?"))]),
        model="mockllm/model",
        log_dir=str(tmp_path),
        display="none",
    )
    index = index_logs([log.location], task_name="chat_task", task_args={}, package=None)
    check_same_items(index, [Sample(id="a", input=chat("Who wins?"))])
    with pytest.raises(LogMismatchError, match="differs"):
        check_same_items(index, [Sample(id="a", input=chat("Who loses?"))])


def test_grading_a_recorded_attempt_reads_its_log_off_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Inspect's sync log readers re-enter a running loop (nest_asyncio). On the loop,
    concurrent regrades corrupted it: IndexError: pop from an empty deque, every sample
    cancelled (FRICTION 44)."""
    import asyncio

    from inspect_ai.solver import TaskState
    from inspect_ai.tool import ToolError

    from inspect_audit import _grade
    from inspect_audit._logs import Attempt, LogIndex

    seen: list[bool] = []

    def reader(*args: object, **kwargs: object) -> None:
        try:
            asyncio.get_running_loop()
            seen.append(True)
        except RuntimeError:
            seen.append(False)
        raise ToolError("read")  # stop here: only where the read ran matters

    monkeypatch.setattr(_grade, "read_eval_log_sample", reader)
    index = LogIndex(
        attempts={
            "7": [
                Attempt(
                    log="x.eval",
                    eval_id="e",
                    model="mockllm/model",
                    sample_id="7",
                    epoch=1,
                    scores={},
                    error=None,
                )
            ]
        }
    )
    state = TaskState(model="m", sample_id="7", epoch=1, input="q", messages=[])
    grade = _grade.grade_tool(state, [], [object()], index)  # type: ignore[list-item]
    with pytest.raises(ToolError, match="read"):
        asyncio.run(grade(answer="", eval_id="e", epoch=1))  # type: ignore[operator]
    assert seen == [False]  # read in a worker thread, with no loop to re-enter


def test_staging_a_samples_logs_happens_off_the_event_loop() -> None:
    import inspect

    from inspect_audit import _investigator

    # the solver reads and writes logs to stage them; it must hand that to a thread
    assert "to_thread.run_sync(sliced_logs" in inspect.getsource(_investigator)


def test_an_image_input_matches_its_log_by_its_bytes(tmp_path: Path) -> None:
    """A benchmark loads an image as a path in its cache; Inspect logs it as a data URI.
    Breadth round: every mathvista investigation was refused as "input differs"."""
    from inspect_ai import Task, eval
    from inspect_ai.dataset import Sample
    from inspect_ai.model import ChatMessageUser, ContentImage, ContentText
    from PIL import Image

    from inspect_audit._task import check_same_items

    picture = tmp_path / "cache" / "45.png"
    picture.parent.mkdir()
    Image.new("RGB", (8, 8), "red").save(picture)

    def item() -> Sample:
        content = [ContentText(text="What colour?"), ContentImage(image=str(picture))]
        return Sample(id="45", input=[ChatMessageUser(content=content)])

    [log] = eval(
        Task(name="image_task", dataset=[item()]),
        model="mockllm/model",
        log_dir=str(tmp_path / "logs"),
        display="none",
    )
    index = index_logs([log.location], task_name="image_task", task_args={}, package=None)
    check_same_items(index, [item()])
    # the same path, other bytes: a different input
    Image.new("RGB", (8, 8), "blue").save(picture)
    with pytest.raises(LogMismatchError, match="differs"):
        check_same_items(index, [item()])
