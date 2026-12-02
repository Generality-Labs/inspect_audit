# AGENTS.md

Working rules for coding agents in this repository. Read this before a substantive change. Where code and this file disagree, raise it; do not quietly pick one.

## What the investigator is

The investigation is the benchmark's own Inspect task with the investigator in place of its solver. Inspect sets each sample up exactly as it did for the evaluated agent (their files, setup script, setup solvers, boxes, target, scorers). We add one box beside theirs for the investigator, and replace only what must be replaced.

| Module             | Owns                                                                                                                 |
| ------------------ | -------------------------------------------------------------------------------------------------------------------- |
| `_task.py`         | `investigation_task`: declared inputs, `task_with(theirs, ...)`, every override, loud refusals                       |
| `_compose.py`      | their compose plus the `investigator` service, merged in Python with their relative paths made absolute              |
| `_k8s.py`          | native built-in-chart Kubernetes values plus the investigator service; preserves provider options and network policy |
| `_investigator.py` | the solver: stages the item and source into the investigator's box, binds tools to the live sample, runs react       |
| `_grade.py`        | `grade`: a copy of the live state with the transcript under test, handed to their scorers                            |
| `_reset.py`        | `reset`: force-recreate their boxes, lay files and run setup again (Docker only)                                     |
| `_logs.py`         | the declared logs: header checks, the attempt index, host-side reading tools                                         |
| `_eval_slice.py`   | an `.eval` log's samples copied as recorded (still compressed) into a slice, the source read by range                |
| `_verdicts.py`     | checks as skills, `record_verdict`, `submit`, one scorer per check                                                   |
| `_image.py`        | `view_image`: an image in a box (the investigator's or the auditor's), SVGs rasterised there                         |
| `_source.py`       | the benchmark's code for the investigator: the task's package followed by import, data files, install specs          |
| `_regrade.py`      | standalone concordance: Inspect's `score_async` on the declared logs, diffed against the recorded grades             |

## What the auditor is

One Inspect task: a react agent in its own box, launching benchmark and investigation jobs. It runs wherever Inspect runs it (a Docker container locally, a pod on Hawk); only its jobs' backend differs.

| Module                | Owns                                                                                                                                                                         |
| --------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `_audit.py`           | `audit`: declared inputs staged on the host, the job tools, the budget tool, the task                                                                                        |
| `dispatch/`           | jobs and where they run (`local`, `hawk`), `policy` and the authoriser, `packages`, the key launcher                                                                         |
| `_log_sources.py`     | every way of naming logs (path, `hawk:` read in place as `hawksrc://`, URL) and a saved findings folder                                                                      |
| `_staging.py`         | the declared inputs on the host: repository snapshot, logs (`logs_access`: remote `.eval`s ranged, samples loaded on demand, or `download`), paper, docs, starting workspace |
| `_repository.py`      | what a benchmark repository says about itself: its task, the paths to snapshot, its paper                                                                                    |
| `_audit_workspace.py` | the auditor's box (Docker compose or k8s values, staging inputs, installing the benchmark), Hawk artifacts                                                                   |
| `_box.py`             | the one way into any box: archive, `write_into`/`copy_into_box`, `install`                                                                                                   |
| `_report.py`          | launched-job records, log provenance, operator turn-taking and outcome scoring                                                                                               |
| `_results.py`         | investigators' verdicts as Inspect Scout results (the one record of them), scanned in on collect                                                                             |
| `_register.py`        | the register: the population, with verdicts read from the Scout results on demand                                                                                            |
| `_spend.py`           | the one owner of money: own calls plus every job's spend so far, the budget stop, the `budget` report                                                                        |
| `_prices.py`          | the one price table (Hawk's), the start-of-audit price check, pricing token counts                                                                                           |
| `_framework.py`       | the framework's one source (`audit/framework.json`) and everything derived from it                                                                                           |
| `_findings.py`        | editable draft, trusted submitted bundle, manifest and checkpointed phase                                                                                                    |
| `_publishing.py`      | native dynamic tool source, publisher packages and standalone `publish` task                                                                                                 |
| `publishers/latex.py` | default pinned GL audit template, generated structure and host/image TeX compilation                                                                                         |
| `publishers/gl.py`    | reviewed GL components and static HTML/PDF output                                                                                                                            |
| `publishers/epoch.py` | the Epoch AI review page from frozen findings; `_epoch.py` holds the derivation and `audit/epoch.json` the rubric                                                            |

Money has one owner, `_spend.Spend`: the auditor's own calls plus every job's spend so far, running or finished, priced by the audit from the job's token counts at Hawk's prices. The operator's `budget_usd` is the one stop (launches stop once spend reaches it; it also bounds the auditor's own calls). No job carries a pre-set cap and nothing is reserved: the auditor manages spend from what `budget` shows (FRICTION 99, 100). A capped per-audit OpenRouter key launcher exists in `dispatch/` but has never been configured. Resume is Inspect's checkpointing of `/workspace`, `/inputs` and the store.

Launch configuration is resolved once into an immutable `LaunchPolicy`. Its snapshot and SHA-256 are saved in Inspect's sample store; resume must match the original policy and auditor model. `/inputs/policy.json` is a readable copy, never authority. Child submissions pass through `AuditAuthorizer` and record the policy digest. The policy's limits are the budget, concurrency and coverage; unsupported policy fields are refused.

Structured YAML accepts `benchmark`, `investigation`, `policy` and `execution` sections (see `examples/audit-policy.yaml`). Hawk children are restricted by default (Hawk's restricted-credentials API; they never receive a user refresh token). Our deployment has no secure token service yet, so the smoke audits temporarily state `credential_mode: user` (FRICTION 93); remove that once restricted launches work. Submission authority currently remains in the auditor's host process. A separate trusted launcher and moving benchmark enumeration out of that process remain work; the policy object alone is not a process-isolation boundary.

## Load-bearing rules

1. **Declared inputs only.** The benchmark task and its arguments, the sample ids, the checks and the logs are passed in. Nothing is inferred from log headers, the registry, the filesystem or naming conventions. If the investigator needs something it was not given, it refuses and says what to declare.
2. **One attempt key: (eval_id, sample_id, epoch).** The same key in two logs is an error. Never pick between inputs.
3. **Logs must match the declared run.** Every header must record the declared task, the declared arguments (and no undeclared ones) and the installed benchmark version. A mismatch is an error, not a warning.
4. **Their task, our solver.** Their services keep their names; their `default` stays the default. Ours is `investigator`. Never rename or rewrite their services.
5. **Their grader runs only when the investigator calls `grade`.** The task's scorers are ours. Their scorers judge with model roles bound from the logs or declared; a scorer that judged with the evaluated model itself is refused.
6. **Override, never inherit.** Every limit, the generate config, epochs, metrics and approval of theirs is replaced explicitly in `investigation_task`.
7. **Fail loudly.** Unsupported inputs raise with the reason. A value the source never recorded is unknown, never a default.
8. **Private Inspect imports in the investigator live in `_reset.py` only.** Everything else uses Inspect's public API. If you need an internal, the answer is an upstream request, not an import.
9. **Only an investigator's own sample enters its box.** The host indexes and checks the declared logs; each investigator gets just its sample's epochs, sliced into an Inspect log in its own box (`/audit/logs/`), never another sample's. Logs are read where they live, by range (`hawk:` as `hawksrc://`): a job never downloads or inflates a whole declared log, and a slice's entries are copied as recorded.

## Unsupported, on purpose

- Benchmarks that prepare their environment inside their solver (SWE-Lancer's `chain([setup, react])`): swapping the solver skips the preparation. Not detectable; documented, not handled.
- Selections containing different per-sample sandboxes. One shared sample sandbox is supported; its declaration is merged with the investigator service at task level.
- `reset` on k8s.
- Custom Kubernetes Helm charts. Native values for the built-in chart and Kubernetes declarations using Compose are supported. Native values retain the declared network policy, so the investigator may be offline.
- The evaluated agent's own tools. The investigator works through `benchmark_bash` and `grade`.

## Tests

- Test behaviour against real Inspect, real logs and real Docker. A test that only checks our code agrees with itself measures nothing.
- `tests/test_investigation.py` runs a real investigation of `tests/fixtures/toy_benchmark` with a scripted mockllm investigator. Docker tests are deselected by default: `uv run pytest -m docker`.
- No model spend in tests. Paid validation runs are separate and need an explicit go.

## Findings handoff

The auditor's draft (`/workspace/findings.json`) is its own: only the `auditor` section. Investigators' verdicts are Scout results, never copied into the draft; submission assembles the bundle's `subject` and `investigators` from the register (FRICTION 92, 102). `submit_findings` validates and freezes the bundle; publishing tools and skills are withheld until this boundary. Afterwards job tools disappear and host launch code refuses new experiments. There is no reopening. The same agent continues, or `inspect_audit/publish` starts a fresh publishing run from the saved bundle. See `docs/findings.md`. Do not introduce a second mutable report findings format into this workflow.

The default latex publisher builds from the audit_reports template shipped in `publishers/template/` at the revision in `publishers/template.json` (that repository is private, so it is shipped, not fetched); `framework.json` and the framework skill's definitions are generated from it. Publisher validation runs before freezing findings. Task setup checks, before the first model call, that something can compile the report: TeX in the auditor's box, host `latexmk` and `pdflatex`, or an available image named by `INSPECT_AUDIT_LATEX_IMAGE`. Agent-authored publishing input is prose only; grades, criterion assignments, counts and evidence remain in the frozen findings. Quotations are excerpts declared by reference (a bundle file, or a message of a referenced log, with its lines), which the publisher reads and redacts itself (`publishers/_excerpt.py`); an excerpt that does not resolve verbatim fails the preview. The publishing phase is given the audit-framework skill, and `publish` stages the framework files, so the writer explains ratings against the rubric they were made with.

The epoch publisher renders Epoch AI's benchmark review. Its rubric is one description, `audit/epoch.json` (the checks, their scales, the 20% scoring threshold, the verdict rule, the page's blocks and limits), staged into `/workspace/analysis/epoch/` by the publisher's `stage` hook; its `epoch-review` skill is given to the auditor through the publisher's `audit_skills`, so an audit whose publisher is epoch rates the rubric's rows in `auditor.ratings` instead of the GL framework. The verdict is derived from those rows and from the sample labels (the auditor's reviews over the investigators' question-labels and grading-labels verdicts), never rated: `ratings.overall` is refused. By default the page ends after its opening (rubric, representative errors, errors table) and the notices; the publisher option `full_page` (`publisher: {name: epoch, full_page: true}`, for `audit` or `publish`) renders every block the verdict shows after them, the disclaimer and the footnotes, with each block's `required` rule applied. Two phases: without supplied logs (the register's subject records them) the log-dependent rows must stay unrated and the review ends Flawed or Incomplete; with logs it can reach Verified. `Rating.fields`, `.impact` and `.override` carry what its rows need; the GL publishers ignore them.

The optional GL web publisher draws through pinned website components. Agent calculations may prepare data from existing evidence; agent-written drawing code is not an input. The optional Playwright dependency and Chromium browser run on the Inspect host. CI exercises actual Docker handoff and HTML/PDF publication without model spend.
