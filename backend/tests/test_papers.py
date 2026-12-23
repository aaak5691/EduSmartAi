"""US-6.1 to US-6.7 question papers with an AI service that is played by the test."""

import asyncio
import io
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from pydantic import ValidationError
from pypdf import PdfReader
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app import ai, ai_worker, papers
from app.config import Settings, settings
from app.models import Difficulty
from app.routers import papers as routes
from app.schemas import DifficultyMix, PaperRequest
from tests.conftest import Person, Records, SchoolFixture, World, call, set_up_records

STUDENT = "Kavya Subramaniam"


@dataclass
class Clock:
    at: datetime = datetime(2026, 9, 15, 6, 0, tzinfo=UTC)

    def now(self) -> datetime:
        # Each reading is a little later, so what comes first is clear.
        self.at += timedelta(milliseconds=1)
        return self.at

    def forward(self, **amount: float) -> None:
        self.at += timedelta(**amount)


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    for module in (ai_worker, routes):
        monkeypatch.setattr(module, "now", clock.now)
    monkeypatch.setattr(papers, "school_today", lambda school: clock.at.date())
    return clock


def question(text: str = "", difficulty: str = "easy", **changes: Any) -> dict[str, Any]:
    text = text or f"What is {uuid.uuid4().hex}?"
    return {"text": text, "options": [], "answer": "It is so.", "difficulty": difficulty} | changes


def mcq(difficulty: str = "easy", **changes: Any) -> dict[str, Any]:
    return question(difficulty=difficulty, options=["1", "2", "3", "4"], answer="B") | changes


def good_draft() -> dict[str, Any]:
    """Matches the request of `ask_for`: 5 easy, 3 medium and 2 hard questions."""
    levels = ["easy"] * 5 + ["medium"] * 3
    return {
        "parts": [
            {"questions": [mcq(level) for level in levels]},
            {"questions": [question(difficulty="hard") for _ in range(2)]},
        ]
    }


@dataclass
class Service:
    """Answers with the next of `answers`, then with good drafts."""

    answers: list[Any] = field(default_factory=list)
    prompts: list[str] = field(default_factory=list)
    cost: Decimal = Decimal("0.25")
    while_asked: Callable[[], Any] | None = None

    async def ask(self, system: str, prompt: str, schema: dict[str, Any]) -> ai.Reply:
        self.prompts.append(f"{system}\n{prompt}\n{json.dumps(schema)}")
        if self.while_asked:
            await self.while_asked()
        one = "text" in schema["properties"]
        answer = self.answers.pop(0) if self.answers else question() if one else good_draft()
        if isinstance(answer, Exception):
            raise answer
        reply = answer if isinstance(answer, ai.Reply) else ai.Reply(data=answer)
        reply.usage = [ai.Usage("test-model", 1000, 2000, self.cost)]
        return reply


@pytest.fixture(autouse=True)
def service(monkeypatch: pytest.MonkeyPatch) -> Service:
    service = Service()
    monkeypatch.setattr(ai, "ask", service.ask)
    monkeypatch.setattr(ai, "is_ready", lambda: True)
    return service


@dataclass
class Desk:
    """A teacher with one class and subject."""

    school: SchoolFixture
    records: Records
    teacher: Person

    def body(self, **changes: Any) -> dict[str, Any]:
        return {
            "class_id": self.records.class_id,
            "subject_id": self.records.subject,
            "title": "Unit test 1",
            "topics": "Fractions, decimals",
            "notes": "Only proper fractions.",
            "duration_minutes": 45,
            "total_marks": "18",
            "parts": [
                {"kind": "mcq", "count": 8, "marks": "1"},
                {"kind": "long", "count": 2, "marks": "5"},
            ],
            "mix": {"easy": 50, "medium": 30, "hard": 20},
        } | changes

    async def ask_for(self, **changes: Any) -> str:
        paper = await call(self.teacher.client, "POST", "/papers", **self.body(**changes))
        return paper["id"]

    async def paper(self, paper_id: str) -> dict[str, Any]:
        return await call(self.teacher.client, "GET", f"/papers/{paper_id}")

    async def draft(self) -> dict[str, Any]:
        """A paper whose draft is ready."""
        paper_id = await self.ask_for()
        await ai_worker.run_once()
        paper = await self.paper(paper_id)
        assert paper["job"]["status"] == "done", paper["job"]
        return paper

    async def set_limit(self, world: World, limit: str) -> None:
        await call(
            world.platform.client,
            "PUT",
            f"/platform/schools/{self.school.id}/ai-limit",
            ai_monthly_limit=limit,
        )


async def set_up_desk(world: World) -> Desk:
    school = await world.make_school()
    records = await set_up_records(school)
    teacher = await world.hire(school, "teacher")
    await records.assign(teacher)
    return Desk(school, records, teacher)


@pytest.fixture
async def desk(world: World) -> Desk:
    return await set_up_desk(world)


# US-6.1 asking


async def test_only_assigned_subjects_are_offered(world: World, desk: Desk) -> None:
    client = desk.records.client
    science = await call(client, "POST", "/academics/subjects", name="Science")
    other = await call(client, "POST", "/academics/classes", name="Class 6")
    options = await call(desk.teacher.client, "GET", "/papers/options")
    assert [(c["name"], [s["name"] for s in c["subjects"]]) for c in options["classes"]] == [
        ("Class 5", ["Maths"])
    ]
    assert options["problem"] is None
    for change in ({"subject_id": science["id"]}, {"class_id": other["id"]}):
        response = await desk.teacher.client.post("/papers", json=desk.body(**change))
        assert response.status_code == 403


async def test_the_draft_has_what_was_asked_for(desk: Desk, service: Service) -> None:
    paper_id = await desk.ask_for()
    waiting = await desk.paper(paper_id)
    assert (waiting["job"]["status"], waiting["content"]) == ("queued", None)
    await ai_worker.run_once()
    paper = await desk.paper(paper_id)
    assert paper["job"]["status"] == "done"
    assert [v["number"] for v in paper["versions"]] == [1]
    assert paper["versions"][0]["by_ai"]
    assert paper["approved_at"] is None
    marks = [[q["marks"] for q in part["questions"]] for part in paper["content"]["parts"]]
    assert marks == [["1"] * 8, ["5"] * 2]
    [prompt] = service.prompts
    for wanted in (
        "Board: CBSE",
        "Class: Class 5",
        "Subject: Maths",
        "Fractions, decimals",
        "Only proper fractions.",
        "45 minutes",
        "8 x multiple choice questions of 1 mark each",
        "2 x long answer questions of 5 marks each",
        "5 easy, 3 medium, 2 hard",
    ):
        assert wanted in prompt


@pytest.mark.parametrize(
    "changes",
    [
        {"total_marks": "20"},
        {"mix": {"easy": 50, "medium": 30, "hard": 30}},
        {"parts": []},
        {"parts": [{"kind": "mcq", "count": 0, "marks": "1"}]},
        {"parts": [{"kind": "mcq", "count": 72, "marks": "0.25"}]},
        {"parts": [{"kind": "essay", "count": 18, "marks": "1"}]},
        {"topics": " "},
        {"notes": "x" * 20_001},
    ],
)
async def test_impossible_requests_are_refused(desk: Desk, changes: dict[str, Any]) -> None:
    response = await desk.teacher.client.post("/papers", json=desk.body(**changes))
    assert response.status_code == 422


@pytest.mark.parametrize(
    ("mix", "questions", "expected"),
    [((50, 30, 20), 10, (5, 3, 2)), ((34, 33, 33), 10, (4, 3, 3)), ((40, 40, 20), 3, (1, 1, 1))],
)
def test_the_mix_is_shared_out(
    mix: tuple[int, ...], questions: int, expected: tuple[int, ...]
) -> None:
    shares = DifficultyMix(**dict(zip(("easy", "medium", "hard"), mix, strict=True)))
    counts = papers.difficulty_counts(shares, questions)
    assert counts == dict(zip(Difficulty, expected, strict=True))


# US-6.2 checking


def _change(part: int, position: int, **changes: Any) -> dict[str, Any]:
    draft = good_draft()
    draft["parts"][part]["questions"][position] |= changes
    return draft


def _fewer() -> dict[str, Any]:
    draft = good_draft()
    draft["parts"][0]["questions"].pop()
    return draft


def _twice() -> dict[str, Any]:
    same = {"text": "What is  one half?"}
    draft = _change(0, 0, **same)
    draft["parts"][0]["questions"][1] |= {"text": "what is one half?"}
    return draft


BAD_DRAFTS = [
    (_fewer(), "Part 1 has 7 questions, not 8."),
    ({"parts": good_draft()["parts"][:1]}, "The draft has 1 parts, not 2."),
    (_change(0, 0, difficulty="hard"), "The draft has 4 easy questions, not 5."),
    (_change(0, 1, options=["1", "2"]), "Question 2 of part 1 does not have 4 options."),
    (
        _change(0, 1, options=["1", "1", "2", "3"]),
        "Question 2 of part 1 has the same option twice.",
    ),
    (
        _change(0, 1, answer="E"),
        "The answer of question 2 of part 1 is not the letter of an option.",
    ),
    (_change(1, 0, answer=" "), "Question 1 of part 2 has no answer."),
    (
        _change(1, 0, options=["1"]),
        "Question 1 of part 2 has options, but it is not multiple choice.",
    ),
    (_change(1, 0, text=r"Find \frac{1}{2}"), "has LaTeX code"),
    (_twice(), "Question 2 of part 1 is asked twice."),
    ({"questions": []}, "The draft was not in the right form."),
    ([], "The draft was not in the right form."),
    (ai.Reply(), "The answer was cut off or was not in the right form."),
]


@pytest.mark.parametrize(("draft", "problem"), BAD_DRAFTS, ids=[p for _, p in BAD_DRAFTS])
async def test_a_draft_that_does_not_match_is_retried_once(
    desk: Desk, service: Service, draft: Any, problem: str
) -> None:
    service.answers = [draft]
    paper = await desk.draft()
    assert len(service.prompts) == 2
    assert problem in service.prompts[1]
    assert len(paper["versions"]) == 1


async def test_the_teacher_is_told_after_the_second_bad_draft(desk: Desk, service: Service) -> None:
    service.answers = [_fewer(), _fewer()]
    paper_id = await desk.ask_for()
    await ai_worker.run_once()
    paper = await desk.paper(paper_id)
    assert paper["job"]["status"] == "failed"
    assert "Part 1 has 7 questions, not 8." in paper["job"]["problem"]
    assert paper["content"] is None
    assert len(service.prompts) == 2

    await call(desk.teacher.client, "POST", f"/papers/{paper_id}/retry")
    await ai_worker.run_once()
    assert (await desk.paper(paper_id))["job"]["status"] == "done"


async def test_small_differences_in_answers_are_accepted(desk: Desk, service: Service) -> None:
    service.answers = [_change(0, 0, answer="(b) 2")]
    paper = await desk.draft()
    assert paper["content"]["parts"][0]["questions"][0]["answer"] == "B"


async def test_a_declined_request_is_not_repeated(desk: Desk, service: Service) -> None:
    service.answers = [ai.Reply(declined=True)]
    paper_id = await desk.ask_for()
    await ai_worker.run_once()
    job = (await desk.paper(paper_id))["job"]
    assert job["status"] == "failed"
    assert "declined" in job["problem"]
    assert len(service.prompts) == 1


# US-6.3 editing, replacing and approving


async def test_every_save_keeps_a_version(desk: Desk) -> None:
    paper = await desk.draft()
    path = f"/papers/{paper['id']}"
    content = paper["content"]
    content["title"] = "Half yearly"
    content["parts"][1]["questions"][0] |= {"answer": "A better answer.", "marks": "7.5"}
    saved = await call(desk.teacher.client, "POST", f"{path}/versions", version=1, content=content)
    assert [(v["number"], v["by_ai"]) for v in saved["versions"]] == [(2, False), (1, True)]
    assert saved["title"] == "Half yearly"
    assert saved["content"]["parts"][1]["questions"][0]["answer"] == "A better answer."
    first = await call(desk.teacher.client, "GET", f"{path}/versions/1")
    assert first["parts"][1]["questions"][0]["answer"] == "It is so."

    late = await desk.teacher.client.post(
        f"{path}/versions", json={"version": 1, "content": content}
    )
    assert late.status_code == 409


@pytest.mark.parametrize(
    "change",
    [{"answer": "E"}, {"answer": "AB"}, {"options": ["1"]}, {"text": " "}, {"marks": "0"}],
)
async def test_an_edit_that_cannot_be_printed_is_refused(desk: Desk, change: dict) -> None:
    paper = await desk.draft()
    paper["content"]["parts"][0]["questions"][0] |= change
    response = await desk.teacher.client.post(
        f"/papers/{paper['id']}/versions", json={"version": 1, "content": paper["content"]}
    )
    assert response.status_code == 422


async def test_one_question_is_replaced(desk: Desk, service: Service) -> None:
    paper = await desk.draft()
    old = paper["content"]["parts"][1]["questions"][0]
    service.answers = [question("What is a mixed number?", "medium")]
    path = f"/papers/{paper['id']}/replace-question"
    body = {"question_id": old["id"], "wish": "Ask about mixed numbers"}
    await call(desk.teacher.client, "POST", path, **body)
    again = await desk.teacher.client.post(path, json=body)
    assert again.status_code == 409
    await ai_worker.run_once()

    new = await desk.paper(paper["id"])
    assert [v["number"] for v in new["versions"]] == [2, 1]
    replaced = new["content"]["parts"][1]["questions"][0]
    assert (replaced["text"], replaced["marks"]) == ("What is a mixed number?", "5")
    assert replaced["id"] != old["id"]
    new["content"]["parts"][1]["questions"][0] = old
    assert new["content"] == paper["content"]
    prompt = service.prompts[-1]
    assert "Ask about mixed numbers" in prompt
    assert old["text"] in prompt


async def test_a_replacement_keeps_the_difficulty(desk: Desk, service: Service) -> None:
    paper = await desk.draft()
    old = paper["content"]["parts"][1]["questions"][0]
    service.answers = [question(difficulty="easy"), old | {"text": old["text"]}]
    await call(
        desk.teacher.client,
        "POST",
        f"/papers/{paper['id']}/replace-question",
        question_id=old["id"],
    )
    await ai_worker.run_once()
    after = await desk.paper(paper["id"])
    assert after["job"]["status"] == "failed"
    assert after["job"]["problem"] == "The question is already in the paper."
    assert "The question is easy, not hard." in service.prompts[-1]
    assert after["content"] == paper["content"]


async def test_an_edit_during_a_replacement_is_kept(desk: Desk, service: Service) -> None:
    paper = await desk.draft()
    content = paper["content"]
    target, other = content["parts"][1]["questions"]
    path = f"/papers/{paper['id']}"

    async def edit() -> None:
        other["answer"] = "Edited meanwhile."
        await call(desk.teacher.client, "POST", f"{path}/versions", version=1, content=content)

    service.while_asked = edit
    service.answers = [question("New one?", "hard")]
    await call(desk.teacher.client, "POST", f"{path}/replace-question", question_id=target["id"])
    await ai_worker.run_once()
    after = await desk.paper(paper["id"])
    first, second = after["content"]["parts"][1]["questions"]
    assert (first["text"], second["answer"]) == ("New one?", "Edited meanwhile.")
    assert len(after["versions"]) == 3


async def test_nothing_is_final_until_approved(desk: Desk) -> None:
    paper = await desk.draft()
    client, path = desk.teacher.client, f"/papers/{paper['id']}"
    approved = await call(client, "POST", f"{path}/approve", version=1)
    assert approved["approved_version"] == 1
    save = {"version": 1, "content": paper["content"]}
    assert (await client.post(f"{path}/versions", json=save)).status_code == 409
    replace = {"question_id": paper["content"]["parts"][0]["questions"][0]["id"]}
    assert (await client.post(f"{path}/replace-question", json=replace)).status_code == 409

    reopened = await call(client, "POST", f"{path}/reopen")
    assert reopened["approved_at"] is None
    await call(client, "POST", f"{path}/versions", **save)
    assert (await client.post(f"{path}/approve", json={"version": 1})).status_code == 409
    log = await call(desk.school.admin.client, "GET", "/audit-events")
    actions = [event["action"] for event in log]
    assert {"paper.approved", "paper.reopened"} <= set(actions)


async def test_a_paper_belongs_to_its_teacher(world: World, desk: Desk) -> None:
    paper = await desk.draft()
    colleague = await world.hire(desk.school, "teacher")
    await desk.records.assign(colleague)
    stranger = (await set_up_desk(world)).teacher
    body = {"version": 1, "content": paper["content"]}
    for client in (colleague.client, stranger.client):
        assert (await call(client, "GET", "/papers"))["total"] == 0
        path = f"/papers/{paper['id']}"
        for response in (
            await client.get(path),
            await client.get(f"{path}/versions/1"),
            await client.get(f"{path}/answer-key.pdf"),
            await client.post(f"{path}/versions", json=body),
            await client.post(f"{path}/approve", json={"version": 1}),
            await client.post(f"{path}/stop"),
            await client.post(f"{path}/retry"),
        ):
            assert response.status_code == 404
    assert (await desk.school.admin.client.get("/papers")).status_code == 403


# US-6.4 printing


def pdf_text(content: bytes) -> str:
    return "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(content)).pages)


async def test_paper_and_key_are_separate_pdfs(desk: Desk, service: Service) -> None:
    service.answers = [
        _change(0, 0, text="Is √16 ≤ 4?", options=["No", "Yes", "Perhaps", "Never"], answer="B")
    ]
    paper = await desk.draft()
    client, path = desk.teacher.client, f"/papers/{paper['id']}"
    draft = await client.get(f"{path}/paper.pdf")
    assert draft.headers["content-type"] == "application/pdf"
    assert "DRAFT, not approved" in pdf_text(draft.content)

    await call(client, "POST", f"{path}/approve", version=1)
    printed = pdf_text((await client.get(f"{path}/paper.pdf")).content)
    for wanted in (
        desk.school.name,
        "Unit test 1",
        "Class: Class 5",
        "Subject: Maths",
        "Time: 45 minutes",
        "Maximum marks: 18",
        "Is √16 ≤ 4?",
        "(B) Yes",
        "Section B: Long answer questions",
        "5 marks",
    ):
        assert wanted in printed
    for unwanted in ("DRAFT", "It is so.", "Answer key"):
        assert unwanted not in printed
    key = pdf_text((await client.get(f"{path}/answer-key.pdf")).content)
    for wanted in (desk.school.name, "Answer key", "Maximum marks: 18", "(B) Yes", "It is so."):
        assert wanted in key
    assert "Is √16" not in key


# US-6.5 limits and use


async def test_past_the_limit_requests_are_refused(
    world: World, desk: Desk, service: Service, clock: Clock
) -> None:
    await desk.set_limit(world, "0.50")
    await desk.draft()
    waiting = await desk.ask_for()
    also_waiting = await desk.ask_for()
    await ai_worker.run_once()
    states = [(await desk.paper(paper))["job"] for paper in (waiting, also_waiting)]
    assert sorted(job["status"] for job in states) == ["done", "failed"]
    assert len(service.prompts) == 2

    refused = await desk.teacher.client.post("/papers", json=desk.body())
    assert refused.status_code == 409
    assert "AI limit for this month" in refused.json()["detail"]
    options = await call(desk.teacher.client, "GET", "/papers/options")
    assert "AI limit for this month" in options["problem"]

    clock.forward(days=16)
    await desk.draft()


async def test_the_month_follows_the_school_clock(
    world: World, desk: Desk, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 00:30 on 1 October in India is still September in UTC.
    clock.at = datetime(2026, 9, 30, 19, 0, tzinfo=UTC)
    monkeypatch.setattr(papers, "school_today", lambda school: datetime(2026, 10, 1).date())
    await desk.draft()
    admin = desk.school.admin.client
    assert (await call(admin, "GET", "/ai-usage?month=2026-09"))["teachers"] == []
    assert len((await call(admin, "GET", "/ai-usage"))["teachers"]) == 1


async def test_a_limit_of_zero_turns_ai_off(world: World, desk: Desk) -> None:
    await desk.set_limit(world, "0")
    refused = await desk.teacher.client.post("/papers", json=desk.body())
    assert refused.json()["detail"] == "AI is turned off for your school."


async def test_use_is_shown_per_teacher(world: World, desk: Desk, service: Service) -> None:
    paper = await desk.draft()
    await call(
        desk.teacher.client,
        "POST",
        f"/papers/{paper['id']}/replace-question",
        question_id=paper["content"]["parts"][1]["questions"][0]["id"],
        wish="Easier",
    )
    await ai_worker.run_once()
    other = await world.hire(desk.school, "teacher")
    await desk.records.assign(other)
    # A refused draft costs money too.
    service.answers = [_fewer()]
    await Desk(desk.school, desk.records, other).draft()
    await (await set_up_desk(world)).draft()

    use = await call(desk.school.admin.client, "GET", "/ai-usage")
    assert (Decimal(use["cost"]), Decimal(use["monthly_limit"])) == (Decimal(1), Decimal(5))
    rows = sorted(
        (t["papers"], t["replaced_questions"], Decimal(t["cost"])) for t in use["teachers"]
    )
    assert rows == [(1, 0, Decimal("0.5")), (1, 1, Decimal("0.5"))]
    assert (await desk.teacher.client.get("/ai-usage")).status_code == 403


async def test_only_the_platform_admin_sets_the_limit(world: World, desk: Desk) -> None:
    path = f"/platform/schools/{desk.school.id}/ai-limit"
    for client in (desk.school.admin.client, desk.teacher.client):
        assert (await client.put(path, json={"ai_monthly_limit": "9"})).status_code == 403
    await desk.set_limit(world, "12.50")
    schools = {s["id"]: s for s in await call(world.platform.client, "GET", "/platform/schools")}
    assert schools[desk.school.id]["ai_monthly_limit"] == "12.50"
    negative = await world.platform.client.put(path, json={"ai_monthly_limit": "-1"})
    assert negative.status_code == 422
    missing = f"/platform/schools/{uuid.uuid4()}/ai-limit"
    response = await world.platform.client.put(missing, json={"ai_monthly_limit": "1"})
    assert response.status_code == 404
    log = await call(desk.school.admin.client, "GET", "/audit-events")
    assert log[0]["details"] == {"from": "5.00", "to": "12.50"}


# US-6.6 when the service is down


async def test_an_outage_keeps_the_request(desk: Desk, service: Service, clock: Clock) -> None:
    service.answers = [ai.Unavailable("down"), ai.Unavailable("down")]
    paper_id = await desk.ask_for()
    await ai_worker.run_once()
    job = (await desk.paper(paper_id))["job"]
    assert (job["status"], job["problem"]) == ("queued", "The AI service is not answering.")
    wait = datetime.fromisoformat(job["next_attempt_at"]) - clock.at
    assert timedelta(seconds=50) < wait <= timedelta(minutes=1)
    assert (await desk.teacher.client.get("/my/sections")).status_code == 200

    await ai_worker.run_once()
    assert len(service.prompts) == 1
    clock.forward(minutes=1)
    await ai_worker.run_once()
    assert len(service.prompts) == 2
    # The teacher does not have to wait for the next attempt.
    await call(desk.teacher.client, "POST", f"/papers/{paper_id}/retry")
    await ai_worker.run_once()
    assert (await desk.paper(paper_id))["job"]["status"] == "done"
    assert (await call(desk.school.admin.client, "GET", "/ai-usage"))["cost"] == "0.250000"


async def test_after_a_day_the_teacher_decides(desk: Desk, service: Service, clock: Clock) -> None:
    service.answers = [ai.Unavailable("down")] * 100
    paper_id = await desk.ask_for()
    asked_at = clock.at
    while (await desk.paper(paper_id))["job"]["status"] == "queued":
        await ai_worker.run_once()
        clock.forward(minutes=30)
    assert timedelta(hours=20) < clock.at - asked_at < timedelta(hours=28)
    service.answers = []
    await call(desk.teacher.client, "POST", f"/papers/{paper_id}/retry")
    await ai_worker.run_once()
    assert (await desk.paper(paper_id))["job"]["status"] == "done"


async def test_a_refused_draft_and_then_an_outage(
    desk: Desk, service: Service, clock: Clock
) -> None:
    service.answers = [_fewer(), ai.Unavailable("down")]
    paper_id = await desk.ask_for()
    await ai_worker.run_once()
    clock.forward(hours=1)
    await ai_worker.run_once()
    assert (await desk.paper(paper_id))["job"]["status"] == "done"
    assert "not answering" not in service.prompts[-1]


async def test_a_stopped_request_is_paid_but_not_saved(desk: Desk, service: Service) -> None:
    paper_id = await desk.ask_for()

    async def stop() -> None:
        await call(desk.teacher.client, "POST", f"/papers/{paper_id}/stop")

    service.while_asked = stop
    await ai_worker.run_once()
    paper = await desk.paper(paper_id)
    assert (paper["job"]["status"], paper["content"]) == ("failed", None)
    assert paper["job"]["problem"] == "You stopped this request."
    assert Decimal((await call(desk.school.admin.client, "GET", "/ai-usage"))["cost"]) > 0


async def test_a_request_survives_a_restart(desk: Desk, service: Service, clock: Clock) -> None:
    paper_id = await desk.ask_for()
    asked = asyncio.Event()

    async def hang() -> None:
        asked.set()
        await asyncio.sleep(60)

    service.while_asked = hang
    worker = asyncio.create_task(ai_worker.run_forever())
    await asyncio.wait_for(asked.wait(), 20)
    assert (await desk.paper(paper_id))["job"]["status"] == "running"
    worker.cancel()
    await asyncio.gather(worker, return_exceptions=True)
    assert (await desk.paper(paper_id))["job"]["status"] == "queued"

    service.while_asked = None
    await ai_worker.run_once()
    assert (await desk.paper(paper_id))["job"]["status"] == "done"


async def test_a_crashed_request_is_taken_over(
    desk: Desk, owner: AsyncEngine, clock: Clock
) -> None:
    paper_id = await desk.ask_for()
    async with owner.begin() as connection:
        await connection.execute(
            text(
                "UPDATE ai_jobs SET status = 'running', attempts = 1, next_attempt_at = :until"
                " WHERE paper_id = :paper"
            ),
            {"until": clock.at + timedelta(minutes=10), "paper": paper_id},
        )
    await ai_worker.run_once()
    assert (await desk.paper(paper_id))["job"]["status"] == "running"
    clock.forward(minutes=11)
    await ai_worker.run_once()
    assert (await desk.paper(paper_id))["job"]["status"] == "done"


async def test_without_a_key_the_teacher_is_told(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ai, "is_ready", lambda: False)
    response = await desk.teacher.client.post("/papers", json=desk.body())
    assert response.status_code == 409
    assert "not set up" in response.json()["detail"]


# US-6.7 student data


async def test_no_personal_details_are_sent(world: World, desk: Desk, service: Service) -> None:
    await desk.records.add_student("ADM-77", full_name=STUDENT)
    paper = await desk.draft()
    await call(
        desk.teacher.client,
        "POST",
        f"/papers/{paper['id']}/replace-question",
        question_id=paper["content"]["parts"][1]["questions"][0]["id"],
        wish="Easier",
    )
    await ai_worker.run_once()
    assert len(service.prompts) == 2
    for prompt in service.prompts:
        for private in (
            STUDENT,
            "Kavya",
            "ADM-77",
            "Meena Rao",
            "9876543210",
            "2015-06-01",
            desk.school.name,
            desk.school.id,
            desk.teacher.email,
            "Test teacher",
            "@",
        ):
            assert private not in prompt


async def test_text_with_a_students_name_is_refused(desk: Desk, service: Service) -> None:
    await desk.records.add_student("1", full_name=STUDENT)
    await desk.records.add_student("2", full_name="राम कुमार")
    client = desk.teacher.client
    for change in (
        {"notes": "Marks: kavya  SUBRAMANIAM, 45"},
        {"topics": "Letters to (Kavya Subramaniam)"},
        {"notes": "राम कुमार को 45 अंक"},
    ):
        response = await client.post("/papers", json=desk.body(**change))
        assert response.status_code == 422
        assert "name of a student" in response.json()["detail"]
    paper = await desk.draft()
    path = f"/papers/{paper['id']}"
    chosen = paper["content"]["parts"][1]["questions"][0]["id"]
    wish = {"question_id": chosen, "wish": f"Easier for {STUDENT}"}
    assert (await client.post(f"{path}/replace-question", json=wish)).status_code == 422

    # A name typed into another question would go along with the paper.
    paper["content"]["parts"][1]["questions"][1]["text"] = f"How tall is {STUDENT}?"
    await call(client, "POST", f"{path}/versions", version=1, content=paper["content"])
    response = await client.post(f"{path}/replace-question", json={"question_id": chosen})
    assert response.status_code == 422
    assert not any("Kavya" in prompt for prompt in service.prompts)
    await desk.ask_for(notes="राम and Kavya are common names. A subramaniam kavya is not.")


# The services themselves, at the level of HTTP


@dataclass
class Web:
    status: int = 200
    body: str = ""
    error: Exception | None = None
    requests: list[httpx2.Request] = field(default_factory=list)

    async def handle(self, _: Any, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.error:
            raise self.error
        kind = "text/event-stream" if self.status == 200 else "application/json"
        return httpx2.Response(
            self.status, headers={"content-type": kind}, content=self.body.encode(), request=request
        )

    def sent(self) -> dict[str, Any]:
        return json.loads(self.requests[-1].content)


@pytest.fixture
def web(monkeypatch: pytest.MonkeyPatch) -> Web:
    monkeypatch.undo()
    web = Web()

    async def handle(transport: Any, request: httpx2.Request) -> httpx2.Response:
        return await web.handle(transport, request)

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", handle)
    monkeypatch.setattr(settings, "nvidia_api_key", "test-nvidia")
    monkeypatch.setattr(settings, "anthropic_api_key", "test-claude")
    return web


def claude_events(answer: str, stop_reason: str = "end_turn", **usage: Any) -> str:
    events = [
        {
            "type": "message_start",
            "message": {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5-6",
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 1000, "output_tokens": 1},
            },
        },
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": answer},
        },
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop_reason, "stop_sequence": None},
            "usage": {"output_tokens": 2000} | usage,
        },
        {"type": "message_stop"},
    ]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)


async def test_claude_is_asked_for_the_schema(web: Web, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "ai_provider", "claude")
    web.body = claude_events('{"parts": []}')
    reply = await ai.ask("Rules", "Write", papers.PAPER_SCHEMA)
    assert reply.data == {"parts": []}
    [used] = reply.usage
    assert (used.model, used.input_tokens, used.output_tokens) == ("claude-opus-5-6", 1000, 2000)
    assert used.cost == Decimal("0.044")
    request = web.requests[0]
    assert request.url.host == "api.anthropic.com"
    assert request.headers["authorization"] == "Bearer test-claude"
    sent = web.sent()
    assert sent["output_config"]["format"]["schema"] == papers.PAPER_SCHEMA
    assert sent["messages"] == [{"role": "user", "content": "Write"}]
    assert "metadata" not in sent


@pytest.mark.parametrize(
    ("stop_reason", "declined"),
    [("max_tokens", False), ("schema_enforcement_failed", False), ("refusal", True)],
)
async def test_unusable_claude_answers(
    web: Web, monkeypatch: pytest.MonkeyPatch, stop_reason: str, declined: bool
) -> None:
    monkeypatch.setattr(settings, "ai_provider", "claude")
    web.body = claude_events('{"parts": []}', stop_reason)
    reply = await ai.ask("Rules", "Write", papers.PAPER_SCHEMA)
    assert (reply.data, reply.declined) == (None, declined)
    assert reply.usage[0].cost > 0


async def test_a_fallback_model_is_counted_at_its_own_price(
    web: Web, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "ai_provider", "claude")
    counts = {"cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    counts |= {"cache_creation": None, "input_tokens": 1000}
    iterations = [
        {"type": "message", "model": "claude-opus-5-6", "output_tokens": 0} | counts,
        {"type": "fallback_message", "model": "claude-opus-4-8", "output_tokens": 2000} | counts,
    ]
    web.body = claude_events("{}", iterations=iterations)
    reply = await ai.ask("Rules", "Write", papers.PAPER_SCHEMA)
    assert [used.cost for used in reply.usage] == [Decimal("0.004"), Decimal("0.055")]


def nvidia_events(*pieces: str, finish: str | None = "stop") -> str:
    chunks: list[dict[str, Any]] = [{"choices": [{"delta": {"reasoning_content": "Hm {"}}]}]
    chunks += [{"choices": [{"delta": {"content": piece}}]} for piece in pieces]
    chunks.append({"choices": [{"delta": {}, "finish_reason": finish}]})
    chunks.append({"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 20}})
    return "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"


async def test_nvidia_gets_the_schema_in_the_prompt(web: Web) -> None:
    web.body = nvidia_events("```json\n{", '"parts": []}', "\n```")
    reply = await ai.ask("Rules", "Write", papers.PAPER_SCHEMA)
    assert reply.data == {"parts": []}
    [used] = reply.usage
    assert (used.input_tokens, used.output_tokens, used.cost) == (10, 20, 0)
    request = web.requests[0]
    assert request.url.host == "integrate.api.nvidia.com"
    assert request.headers["authorization"] == "Bearer test-nvidia"
    assert json.dumps(papers.PAPER_SCHEMA) in web.sent()["messages"][0]["content"]


async def test_a_cut_off_nvidia_answer_is_not_used(web: Web) -> None:
    web.body = nvidia_events('{"parts": []}', finish="length")
    assert (await ai.ask("Rules", "Write", papers.PAPER_SCHEMA)).data is None


@pytest.mark.parametrize("provider", ["claude", "nvidia"])
@pytest.mark.parametrize("problem", ["status", "network", "half"])
async def test_a_service_that_does_not_answer(
    web: Web, monkeypatch: pytest.MonkeyPatch, provider: str, problem: str
) -> None:
    monkeypatch.setattr(settings, "ai_provider", provider)
    if problem == "status":
        web.status, web.body = 401, '{"type": "error", "error": {"type": "x", "message": "no"}}'
    elif problem == "network":
        web.error = httpx2.ConnectTimeout("no network")
        monkeypatch.setattr(
            "anthropic._base_client.BaseClient._calculate_retry_timeout", lambda *_: 0
        )
    else:
        web.body = (
            nvidia_events("{", finish=None)
            if provider == "nvidia"
            else claude_events("{").split("event: message_delta")[0]
        )
    with pytest.raises(ai.Unavailable):
        await ai.ask("Rules", "Write", papers.PAPER_SCHEMA)


def test_production_uses_claude_only() -> None:
    live = {
        "environment": "production",
        "smtp_host": "x",
        "alert_email": "alerts@x.example",
        "app_url": "https://x.example",
    }
    base = settings.model_dump() | {"ai_provider": None}
    assert Settings(**(base | live)).ai_provider == "claude"
    assert Settings(**base).ai_provider == "nvidia"
    with pytest.raises(ValidationError, match="must be claude"):
        Settings(**(base | live | {"ai_provider": "nvidia"}))


def test_a_paper_request_is_kept_as_typed() -> None:
    parts = [{"kind": "short", "count": 3, "marks": "2.5"}]
    ids = {"class_id": uuid.uuid4(), "subject_id": uuid.uuid4()}
    request = PaperRequest(
        **ids,
        title="T",
        topics="x",
        duration_minutes=30,
        total_marks="7.5",
        parts=parts,
        mix={"easy": 100, "medium": 0, "hard": 0},
    )
    assert PaperRequest.model_validate(request.model_dump(mode="json")) == request
