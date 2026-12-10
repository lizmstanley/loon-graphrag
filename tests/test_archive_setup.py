import json
import shlex

import pytest

from loon_graphrag import archive_setup
from loon_graphrag.archive_setup import (
    ArchiveSetupError,
    Plan,
    Step,
    YearChoice,
    choose_model,
    choose_years,
    fetch_pdfs,
    mcp_config,
    plan,
    run_steps,
    server_args,
    steps,
)
from loon_graphrag.issue import Publication
from loon_graphrag.model_setup import SetupError


def test_default_years_are_the_last_ten_public_ones():
    choice = choose_years(None, False, current_year=2026)

    assert choice == YearChoice(range(2015, 2025), is_all=False)
    assert choice.fetch_args() == ["2015-2024"]


def test_years_are_cut_to_the_public_ones():
    choice = choose_years(range(2020, 2027), False, current_year=2026)

    assert choice.years == range(2020, 2025)
    assert choice.fetch_args() == ["2020-2024"]


def test_all_asks_fetch_for_every_listed_year():
    choice = choose_years(None, True, current_year=2026)

    assert choice.years == range(1929, 2025)
    assert choice.fetch_args() == ["--all"]


def test_only_members_only_years_is_an_error():
    with pytest.raises(ArchiveSetupError, match="no public year in 2025-2026"):
        choose_years(range(2025, 2027), False, current_year=2026)


@pytest.mark.parametrize(
    ("years", "newsletter"),
    [
        (range(2010, 2016), range(2013, 2016)),
        (range(1950, 1960), range(2013, 1960)),
    ],
    ids=["overlap", "before"],
)
def test_newsletter_years_start_with_its_first_year(years, newsletter):
    assert YearChoice(years, is_all=False).newsletter_years == newsletter


def test_plan_counts_only_the_work_not_on_disk(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in (
        "data/pdfs/2023.pdf",
        "data/chunks/2023.jsonl",
        "data/pdfs/1990.pdf",
        "data/newsletter/pdfs/minnesota-birding-2024-03.pdf",
        "data/reference/mou-pages/viewer/viewer.html",
        "data/reference/mou-pages/seasons/year-1990-season-Fall.html",
    ):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).touch()

    work = plan(YearChoice(range(2023, 2025), is_all=False))

    assert work == Plan(
        reference_pages=878,
        journal_downloads=1,
        newsletter_downloads=1,
        journal_extracts=2,
        newsletter_extracts=6 + 1,
    )


def test_plan_counts_no_reference_page_once_the_reference_files_are_written(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data/reference").mkdir(parents=True)
    (tmp_path / "data/reference/state_checklist.jsonl").touch()

    assert plan(YearChoice(range(2023, 2025), is_all=False)).reference_pages == 0


def test_plan_size_adds_journal_years_and_newsletter_issues():
    work = Plan(
        0, journal_downloads=10, newsletter_downloads=10, journal_extracts=0, newsletter_extracts=0
    )

    assert work.megabytes == 10 * 12 + 10 * 6 * 3


def test_plan_time_grows_with_each_year_to_extract():
    nothing = Plan(0, 0, 0, 0, 0)
    one_year = Plan(0, 0, 0, journal_extracts=1, newsletter_extracts=0)

    assert one_year.minutes - nothing.minutes == 21 + 1


@pytest.mark.parametrize(
    ("opensearch_url", "neo4j_url", "started"),
    [
        ("http://localhost:9200", "bolt://localhost:7688", [("opensearch", "neo4j")]),
        ("http://localhost:19200", "bolt://localhost:7688", [("neo4j",)]),
        ("http://localhost:19200", "bolt://localhost:17688", []),
    ],
    ids=["defaults", "one-elsewhere", "both-elsewhere"],
)
def test_docker_starts_only_the_services_at_their_default_addresses(
    monkeypatch, opensearch_url, neo4j_url, started
):
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(archive_setup, "start_services", lambda names: calls.append(tuple(names)))
    choice = YearChoice(range(2024, 2025), is_all=False)

    planned = steps(choice, opensearch_url, neo4j_url)
    for step in planned:
        if step.title == "Start the services in Docker":
            step.run()

    assert calls == started


def test_a_pdf_fetch_waits_out_the_last_fetch_command_first(monkeypatch):
    calls: list[object] = []
    monkeypatch.setattr(archive_setup.time, "sleep", calls.append)
    monkeypatch.setattr(archive_setup.fetch, "main", calls.append)

    fetch_pdfs(YearChoice(range(2014, 2015), is_all=False), Publication.NEWSLETTER)

    assert calls == [5.0, ["--publication", "newsletter", "2014-2014"]]


def test_no_newsletter_years_sends_no_request(monkeypatch):
    calls: list[object] = []
    monkeypatch.setattr(archive_setup.time, "sleep", calls.append)
    monkeypatch.setattr(archive_setup.fetch, "main", calls.append)

    fetch_pdfs(YearChoice(range(1950, 1960), is_all=False), Publication.NEWSLETTER)

    assert calls == []


def test_a_skippable_failure_is_recorded_and_the_next_step_runs():
    ran: list[str] = []

    def fails() -> None:
        raise SystemExit("fetch: 1 files failed; run again to retry them")

    failures = run_steps(
        [Step("download", fails, is_skippable=True), Step("index", lambda: ran.append("index"))]
    )

    assert failures == ["fetch: 1 files failed; run again to retry them"]
    assert ran == ["index"]


def test_a_failure_the_rest_depend_on_stops_the_run():
    ran: list[str] = []

    def fails() -> None:
        raise SystemExit("fetch: gave up")

    with pytest.raises(SystemExit, match="gave up"):
        run_steps([Step("reference", fails), Step("index", lambda: ran.append("index"))])

    assert ran == []


class Answers:
    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.answers.pop(0)


@pytest.fixture
def model_setups(monkeypatch):
    calls: list[object] = []
    monkeypatch.setattr(archive_setup, "run_setup", lambda path, *_, **__: calls.append(path))
    return calls


def test_a_saved_model_is_kept_without_asking(tmp_path, model_setups):
    env = tmp_path / ".env"
    env.write_text("LOON_MODEL_PROVIDER=anthropic\n", encoding="utf-8")
    ask = Answers()

    choose_model(env, is_interactive=True, ask=ask, say=lambda _: None)

    assert ask.prompts == []
    assert model_setups == []


def test_no_terminal_skips_the_model_without_asking(tmp_path, model_setups):
    said: list[str] = []
    ask = Answers()

    choose_model(tmp_path / ".env", is_interactive=False, ask=ask, say=said.append)

    assert ask.prompts == []
    assert model_setups == []
    assert "uv run loon-model-setup" in said[-1]


@pytest.mark.parametrize(("answer", "runs"), [("", 0), ("n", 0), ("y", 1), ("Yes", 1)])
def test_model_setup_runs_only_on_yes(tmp_path, model_setups, answer, runs):
    choose_model(tmp_path / ".env", is_interactive=True, ask=Answers(answer), say=lambda _: None)

    assert len(model_setups) == runs


def test_a_failed_model_setup_lets_setup_finish(tmp_path, monkeypatch):
    def fails(*_, **__):
        raise SetupError("the model did not answer")

    monkeypatch.setattr(archive_setup, "run_setup", fails)
    said: list[str] = []

    choose_model(tmp_path / ".env", is_interactive=True, ask=Answers("y"), say=said.append)

    assert said[-1].startswith("model_setup: the model did not answer; nothing was saved.")


def test_no_answer_at_the_prompt_skips_the_model(tmp_path, model_setups):
    def end_of_input(_: str) -> str:
        raise EOFError

    said: list[str] = []

    choose_model(tmp_path / ".env", is_interactive=True, ask=end_of_input, say=said.append)

    assert model_setups == []
    assert said[-1].startswith("No answer, so no model was chosen.")


def test_mcp_config_fills_in_the_checkout_path(tmp_path):
    checkout = tmp_path / "My Projects" / "loon-graphrag"

    text = mcp_config(checkout, [])

    args = ["--directory", str(checkout), "run", "loon-mcp"]
    claude_code = next(line for line in text.splitlines() if "claude mcp add" in line)
    assert shlex.split(claude_code) == ["claude", "mcp", "add", "loon-graphrag", "--", "uv", *args]
    desktop = json.loads(text[text.index("{") : text.rindex("}") + 1])
    assert desktop == {"mcpServers": {"loon-graphrag": {"command": "uv", "args": args}}}


def test_server_args_name_only_services_away_from_their_defaults():
    assert server_args("http://localhost:9200", "bolt://localhost:7688") == []
    assert server_args("http://localhost:19200", "bolt://localhost:17688") == [
        "--url",
        "http://localhost:19200",
        "--neo4j-url",
        "bolt://localhost:17688",
    ]


def test_setup_outside_the_checkout_stops_before_any_step(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SystemExit, match="run setup from the loon-graphrag folder"):
        archive_setup.main([])


def test_missing_extras_name_the_command_that_installs_them(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "docker-compose.yml").touch()
    monkeypatch.setattr(archive_setup, "missing_modules", lambda: ["docling"])

    with pytest.raises(SystemExit, match=r"missing docling; .*uv run --all-extras loon-setup"):
        archive_setup.main([])
