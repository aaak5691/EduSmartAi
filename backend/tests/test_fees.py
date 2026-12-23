"""US-4.1 to US-4.7 fee structures, dues, concessions, payments, receipts and reports."""

import asyncio
import csv
import io
import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient, Response
from pypdf import PdfReader
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.database import session_factory, set_context
from app.receipts import Receipt, ReceiptLine, draw_receipt, money
from app.routers import fee_accounts, fees, mine
from tests.conftest import (
    GUARDIAN,
    Person,
    Records,
    SchoolFixture,
    World,
    call,
    link_token,
    new_client,
    set_up_records,
)

TODAY = date(2026, 9, 15)
TERMS = [("Term 1", "2026-06-10", "5000.00"), ("Term 2", "2026-10-10", "4000.50")]


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch: pytest.MonkeyPatch) -> None:
    set_today(monkeypatch, TODAY)


def set_today(monkeypatch: pytest.MonkeyPatch, day: date) -> None:
    for module in (fees, fee_accounts, mine):
        monkeypatch.setattr(module, "school_today", lambda school: day)


@pytest.fixture
async def school(world: World) -> SchoolFixture:
    return await world.make_school()


@pytest.fixture
async def records(school: SchoolFixture) -> Records:
    return await set_up_records(school)


@pytest.fixture
async def accountant(world: World, school: SchoolFixture, records: Records) -> AsyncClient:
    return (await world.hire(school, "accountant")).client


def structure_body(records: Records, **changes: Any) -> dict[str, Any]:
    return {
        "academic_year_id": records.year,
        "class_id": records.class_id,
        "instalments": [
            {
                "name": "Term 1",
                "due_on": "2026-06-10",
                "items": [
                    {"name": "Tuition", "amount": "5000"},
                    {"name": "Transport", "amount": "1200.50"},
                ],
            }
        ],
    } | changes


async def account(client: AsyncClient, student: str) -> dict[str, Any]:
    return await call(client, "GET", f"/fees/students/{student}")


async def pay(client: AsyncClient, student: str, amount: str, **changes: Any) -> Response:
    body = {"request_key": str(uuid.uuid4()), "amount": amount, "method": "cash"} | changes
    return await client.post(f"/fees/students/{student}/payments", json=body)


async def concede(client: AsyncClient, student: str, **changes: Any) -> Response:
    body = {"kind": "percentage", "value": "10", "reason": "Sibling"} | changes
    return await client.post(f"/fees/students/{student}/concessions", json=body)


def csv_rows(response: Response) -> list[dict[str, str]]:
    assert response.status_code == 200, response.text
    return list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))


def pdf_text(content: bytes) -> str:
    return " ".join(PdfReader(io.BytesIO(content)).pages[0].extract_text().split())


async def log_actions(records: Records) -> list[dict[str, Any]]:
    events = await call(records.client, "GET", "/audit-events")
    return [event for event in events if event["action"].startswith("fees.")]


# US-4.1


async def test_accountant_creates_a_structure(accountant: AsyncClient, records: Records) -> None:
    await call(accountant, "POST", "/fees/structures", **structure_body(records))
    [structure] = await call(accountant, "GET", "/fees/structures")
    assert (structure["class_name"], structure["in_use"]) == ("Class 5", False)
    assert structure["total"] == "6200.50"
    [term] = structure["instalments"]
    assert (term["name"], term["due_on"], term["number"]) == ("Term 1", "2026-06-10", 1)
    assert term["items"] == [
        {"name": "Tuition", "amount": "5000.00"},
        {"name": "Transport", "amount": "1200.50"},
    ]


async def test_unused_structure_is_edited_and_used_one_is_replaced(
    accountant: AsyncClient, records: Records
) -> None:
    student = await records.add_student("1")
    first = await records.add_structure([TERMS[0]])
    second = await records.add_structure(TERMS, replaces=first["id"])
    assert len(await call(accountant, "GET", "/fees/structures")) == 1

    await call(accountant, "POST", "/fees/dues", instalment_id=second["instalments"][0]["id"])
    dearer = [(name, due_on, "9000") for name, due_on, _ in TERMS]
    third = await records.add_structure(dearer, replaces=second["id"])
    active, old = await call(accountant, "GET", "/fees/structures")
    assert active["id"] == third["id"] and active["replaced_at"] is None
    assert old["id"] == second["id"] and old["replaced_at"] and old["in_use"]
    assert old["total"] == "9000.50"

    # The first term keeps its old amount, and only the second takes the new one.
    for instalment in third["instalments"]:
        await call(accountant, "POST", "/fees/dues", instalment_id=instalment["id"])
    dues = (await account(accountant, student))["dues"]
    assert [due["amount"] for due in dues] == ["5000.00", "9000.00"]


async def test_replacing_needs_the_version_on_screen(
    accountant: AsyncClient, records: Records
) -> None:
    first = await records.add_structure(TERMS)
    for stale in (None, str(uuid.uuid4())):
        response = await accountant.post(
            "/fees/structures", json=structure_body(records, replaces_id=stale)
        )
        assert response.status_code == 409
    response = await accountant.post("/fees/dues", json={"instalment_id": str(uuid.uuid4())})
    assert response.status_code == 404


async def test_two_first_versions_at_once_leave_one(
    accountant: AsyncClient, records: Records
) -> None:
    responses = await asyncio.gather(
        *(accountant.post("/fees/structures", json=structure_body(records)) for _ in range(3))
    )
    assert sorted(response.status_code for response in responses) == [201, 409, 409]


@pytest.mark.parametrize("amount", ["0", "-5", "10.005", "abc", "1000000000"])
async def test_wrong_amounts_are_refused(
    accountant: AsyncClient, records: Records, amount: str
) -> None:
    body = structure_body(records)
    body["instalments"][0]["items"][0]["amount"] = amount
    assert (await accountant.post("/fees/structures", json=body)).status_code == 422


async def test_due_dates_must_fit_the_year_and_be_in_order(
    accountant: AsyncClient, records: Records
) -> None:
    body = structure_body(records)
    body["instalments"][0]["due_on"] = "2062-06-10"
    assert (await accountant.post("/fees/structures", json=body)).status_code == 409
    body = structure_body(records)
    body["instalments"].append(body["instalments"][0] | {"name": "T2", "due_on": "2026-05-01"})
    assert (await accountant.post("/fees/structures", json=body)).status_code == 422


# US-4.2


async def test_dues_are_created_once(accountant: AsyncClient, records: Records) -> None:
    one = await records.add_student("1")
    structure = await records.add_structure(TERMS)
    term = structure["instalments"][0]
    assert term["not_charged"] == 1
    assert await call(accountant, "POST", "/fees/dues", instalment_id=term["id"]) == {
        "created": 1,
        "already_charged": 0,
    }
    # A student who joins later is picked up by running it again.
    two = await records.add_student("2")
    assert await call(accountant, "POST", "/fees/dues", instalment_id=term["id"]) == {
        "created": 1,
        "already_charged": 1,
    }
    for student in (one, two):
        assert (await account(accountant, student))["balance"] == "5000.00"
    [structure] = await call(accountant, "GET", "/fees/structures")
    assert [part["not_charged"] for part in structure["instalments"]] == [0, 2]


async def test_creating_dues_twice_at_once_does_not_double_them(
    accountant: AsyncClient, records: Records
) -> None:
    students = [await records.add_student(str(number)) for number in range(3)]
    structure = await records.add_structure(TERMS)
    body = {"instalment_id": structure["instalments"][0]["id"]}
    responses = await asyncio.gather(
        *(accountant.post("/fees/dues", json=body) for _ in range(3))
    )
    assert sorted(response.json()["created"] for response in responses) == [0, 0, 3]
    assert len((await account(accountant, students[0]))["dues"]) == 1


async def test_replaced_structure_cannot_create_dues(
    accountant: AsyncClient, records: Records
) -> None:
    await records.add_student("1")
    old = await records.charge([TERMS[0]])
    await records.add_structure(TERMS, replaces=old["id"])
    response = await accountant.post(
        "/fees/dues", json={"instalment_id": old["instalments"][0]["id"]}
    )
    assert response.status_code == 409


async def test_class_without_students_has_nothing_to_charge(
    accountant: AsyncClient, records: Records
) -> None:
    structure = await records.add_structure(TERMS)
    response = await accountant.post(
        "/fees/dues", json={"instalment_id": structure["instalments"][0]["id"]}
    )
    assert response.status_code == 409


# US-4.3


async def test_concession_reduces_dues_now_and_later(
    accountant: AsyncClient, records: Records
) -> None:
    student = await records.add_student("1")
    structure = await records.add_structure(TERMS)
    first, second = (part["id"] for part in structure["instalments"])
    await call(accountant, "POST", "/fees/dues", instalment_id=first)
    assert (await concede(records.client, student, value="12.5")).status_code == 201
    await call(accountant, "POST", "/fees/dues", instalment_id=second)

    shown = await account(accountant, student)
    # 12.5% of 4000.50 is 500.0625, rounded to 500.06.
    assert [due["concession"] for due in shown["dues"]] == ["625.00", "500.06"]
    assert shown["balance"] == "7875.44"
    [concession] = shown["concessions"]
    assert (concession["reason"], concession["total"]) == ("Sibling", "1125.06")
    event = next(
        item for item in await log_actions(records) if item["action"] == "fees.concession_given"
    )
    assert event["details"]["reason"] == "Sibling"
    assert event["details"]["admission_number"] == "1"


async def test_concession_on_one_instalment(accountant: AsyncClient, records: Records) -> None:
    student = await records.add_student("1")
    await records.charge(TERMS)
    first = (await account(accountant, student))["dues"][0]["id"]
    too_big = await concede(
        records.client, student, kind="amount", value="5000.01", invoice_id=first
    )
    assert too_big.status_code == 409
    response = await concede(records.client, student, kind="amount", value="700", invoice_id=first)
    assert response.status_code == 201
    shown = await account(accountant, student)
    assert [due["balance"] for due in shown["dues"]] == ["4300.00", "4000.50"]
    assert shown["concessions"][0]["instalment"] == "Term 1"


async def test_concessions_never_go_below_zero(accountant: AsyncClient, records: Records) -> None:
    student = await records.add_student("1")
    await records.charge(TERMS)
    await pay(accountant, student, "5000")
    for _ in range(2):
        assert (await concede(records.client, student, value="60")).status_code == 201
    shown = await account(accountant, student)
    assert [due["balance"] for due in shown["dues"]] == ["0.00", "0.00"]
    assert [due["concession"] for due in shown["dues"]] == ["0.00", "4000.50"]


async def test_withdrawn_concession_is_due_again(
    accountant: AsyncClient, records: Records
) -> None:
    student = await records.add_student("1")
    await records.charge([TERMS[0]])
    await concede(records.client, student)
    [concession] = (await account(accountant, student))["concessions"]
    path = f"/fees/concessions/{concession['id']}/withdraw"
    assert (await accountant.post(path, json={"reason": "Typed wrong"})).status_code == 403
    assert (await records.client.post(path, json={"reason": " "})).status_code == 422
    assert (await records.client.post(path, json={"reason": "Typed wrong"})).status_code == 204
    assert (await records.client.post(path, json={"reason": "Again"})).status_code == 409
    shown = await account(accountant, student)
    assert shown["balance"] == "5000.00"
    assert shown["concessions"][0]["withdrawn_reason"] == "Typed wrong"


async def test_concession_needs_an_admin_a_reason_and_a_sane_value(
    accountant: AsyncClient, records: Records
) -> None:
    student = await records.add_student("1")
    await records.charge(TERMS)
    assert (await concede(accountant, student)).status_code == 403
    assert (await concede(records.client, student, reason="")).status_code == 422
    assert (await concede(records.client, student, value="101")).status_code == 422


# US-4.4


async def test_part_payments_fill_the_oldest_dues_first(
    accountant: AsyncClient, records: Records
) -> None:
    student = await records.add_student("1")
    await records.charge(TERMS)
    first = await pay(accountant, student, "3000", method="upi", reference="UPI-77")
    assert first.status_code == 201, first.text
    assert first.json()["receipt"] == "2026-27/00001"
    shown = await account(accountant, student)
    assert (shown["balance"], shown["overdue"]) == ("6000.50", "2000.00")
    await pay(accountant, student, "2500.25")
    shown = await account(accountant, student)
    assert [due["paid"] for due in shown["dues"]] == ["5000.00", "500.25"]
    assert [entry["receipt"] for entry in shown["payments"]] == ["2026-27/00002", "2026-27/00001"]
    assert shown["payments"][1]["reference"] == "UPI-77"
    refused = await pay(accountant, student, "3500.26")
    assert refused.status_code == 409
    assert "₹3,500.25" in refused.json()["detail"]


async def test_submitting_twice_gives_one_receipt(
    accountant: AsyncClient, records: Records
) -> None:
    student, other = await records.add_student("1"), await records.add_student("2")
    await records.charge(TERMS)
    key = str(uuid.uuid4())
    responses = await asyncio.gather(
        *(pay(accountant, student, "1000", request_key=key) for _ in range(4))
    )
    assert {response.status_code for response in responses} == {201}
    assert len({response.json()["id"] for response in responses}) == 1
    assert len((await account(accountant, student))["payments"]) == 1
    changed = await pay(accountant, student, "1001", request_key=key)
    elsewhere = await pay(accountant, other, "1000", request_key=key)
    assert (changed.status_code, elsewhere.status_code) == (409, 409)


async def test_receipt_numbers_have_no_gaps(accountant: AsyncClient, records: Records) -> None:
    students = [await records.add_student(str(number)) for number in range(4)]
    await records.charge([TERMS[0]])
    attempts = [pay(accountant, student, "100") for student in students for _ in range(3)]
    attempts += [pay(accountant, student, "99999") for student in students]
    responses = await asyncio.gather(*attempts)
    receipts = sorted(
        response.json()["receipt"] for response in responses if response.status_code == 201
    )
    assert receipts == [f"2026-27/{number:05}" for number in range(1, 13)]


async def test_two_payments_at_once_cannot_pay_too_much(
    accountant: AsyncClient, records: Records
) -> None:
    student = await records.add_student("1")
    await records.charge([TERMS[0]])
    responses = await asyncio.gather(*(pay(accountant, student, "3000") for _ in range(3)))
    assert sorted(response.status_code for response in responses) == [201, 409, 409]
    assert (await account(accountant, student))["balance"] == "2000.00"


async def test_receipts_start_again_in_a_new_year(
    accountant: AsyncClient, records: Records
) -> None:
    student = await records.add_student("1")
    await records.charge([TERMS[0]])
    await pay(accountant, student, "100")
    year = await call(
        records.client,
        "POST",
        "/academics/years",
        name="2027-28",
        starts_on="2027-04-01",
        ends_on="2028-03-31",
    )
    await call(records.client, "POST", f"/academics/years/{year['id']}/make-current")
    # Last year's dues can still be paid, and last year's fees can no longer be changed.
    response = await pay(accountant, student, "100")
    assert response.json()["receipt"] == "2027-28/00001"
    refused = await accountant.post("/fees/structures", json=structure_body(records))
    assert refused.status_code == 409


async def test_receipt_pdf(
    accountant: AsyncClient, school: SchoolFixture, records: Records
) -> None:
    student = await records.add_student("ADM-1")
    await records.charge(TERMS)
    payment = (await pay(accountant, student, "5500", method="cheque", reference="000123")).json()
    response = await accountant.get(f"/fees/payments/{payment['id']}/receipt")
    assert response.headers["content-type"] == "application/pdf"
    assert "receipt-2026-27-00001.pdf" in response.headers["content-disposition"]
    shown = pdf_text(response.content)
    for part in (
        school.name,
        "2026-27/00001",
        "15 Sep 2026",
        "Student ADM-1",
        "Cheque",
        "000123",
        "Class 5, Term 1, 2026-27",
        "5,500.00",
        "500.00",
    ):
        assert part in shown, part
    assert "REVERSED" not in shown


def test_receipt_prints_other_scripts() -> None:
    receipt = Receipt(
        school="ज्ञान विद्यालय",
        name="2026-27/00001",
        received_on=TODAY,
        student="அருண் குமார்",
        admission_number="1",
        method="cash",
        reference=None,
        lines=[ReceiptLine("Class 5", Decimal("1"))],
        total=Decimal("1"),
        reversed_on=None,
    )
    fonts = PdfReader(io.BytesIO(draw_receipt(receipt))).pages[0]["/Resources"]["/Font"]
    names = " ".join(str(font.get_object()["/BaseFont"]) for font in fonts.values())
    assert "Devanagari" in names and "Tamil" in names and "Bengali" not in names


@pytest.mark.parametrize(
    ("amount", "expected"),
    [
        ("0", "₹0.00"),
        ("999.5", "₹999.50"),
        ("1000", "₹1,000.00"),
        ("123456.78", "₹1,23,456.78"),
        ("12345678", "₹1,23,45,678.00"),
        ("-1500", "-₹1,500.00"),
    ],
)
def test_money_is_grouped_the_indian_way(amount: str, expected: str) -> None:
    assert money(Decimal(amount)) == expected


# US-4.5


async def test_reversal_is_a_new_entry(accountant: AsyncClient, records: Records) -> None:
    student = await records.add_student("1")
    await records.charge(TERMS)
    payment = (await pay(accountant, student, "6000", method="cheque")).json()
    path = f"/fees/payments/{payment['id']}/reverse"
    assert (await accountant.post(path, json={"reason": ""})).status_code == 422
    responses = await asyncio.gather(
        *(accountant.post(path, json={"reason": "Cheque bounced"}) for _ in range(2))
    )
    assert sorted(response.status_code for response in responses) == [204, 409]

    shown = await account(accountant, student)
    assert shown["balance"] == "9000.50"
    reversal, original = shown["payments"]
    assert (reversal["kind"], reversal["amount"]) == ("reversal", "-6000.00")
    assert (reversal["receipt"], reversal["reason"]) == (original["receipt"], "Cheque bounced")
    assert original["reversed"] and original["amount"] == "6000.00"
    receipt = await accountant.get(f"/fees/payments/{payment['id']}/receipt")
    assert "REVERSED on 15 Sep 2026" in pdf_text(receipt.content)
    # A reversal is not a payment: it has no receipt and cannot itself be reversed.
    for method, action in (("GET", "receipt"), ("POST", "reverse")):
        body = {"reason": "x"} if method == "POST" else None
        response = await accountant.request(
            method, f"/fees/payments/{reversal['id']}/{action}", json=body
        )
        assert response.status_code == 404
    # The number of the reversed receipt is not used again.
    assert (await pay(accountant, student, "1")).json()["receipt"] == "2026-27/00002"
    assert [event["action"] for event in await log_actions(records)][:2] == [
        "fees.payment_recorded",
        "fees.payment_reversed",
    ]


@pytest.mark.parametrize("table", ["invoices", "concession_lines", "payments", "payment_lines"])
@pytest.mark.parametrize("change", ["UPDATE {} SET amount = 1", "DELETE FROM {}"])
async def test_the_books_cannot_be_rewritten(
    school: SchoolFixture, records: Records, table: str, change: str
) -> None:
    async with session_factory() as db:
        await set_context(db, "school", school_id=uuid.UUID(school.id))
        with pytest.raises(DBAPIError, match="permission denied"):
            await db.execute(text(change.format(table)))


# US-4.6


async def test_day_collection_by_method(
    accountant: AsyncClient, records: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    student = await records.add_student("1", full_name="=Asha")
    await records.charge(TERMS)
    set_today(monkeypatch, TODAY - timedelta(days=1))
    earlier = (await pay(accountant, student, "1000")).json()
    set_today(monkeypatch, TODAY)
    await pay(accountant, student, "2000")
    await pay(accountant, student, "500.50", method="upi")
    await call(accountant, "POST", f"/fees/payments/{earlier['id']}/reverse", reason="Wrong child")

    today = await call(accountant, "GET", "/fees/collection")
    totals = {item["method"]: item for item in today["totals"]}
    assert totals["cash"] == {
        "method": "cash",
        "received": "2000.00",
        "reversed": "1000.00",
        "net": "1000.00",
    }
    assert totals["upi"]["net"] == "500.50"
    assert (totals["cheque"]["net"], today["net"], len(today["entries"])) == ("0.00", "1500.50", 3)
    yesterday = await call(accountant, "GET", "/fees/collection?day=2026-09-14")
    assert yesterday["net"] == "1000.00"

    rows = csv_rows(await accountant.get("/fees/collection/export?day=2026-09-15"))
    assert [row["entry"] for row in rows] == ["reversal", "payment", "payment"] + ["total"] * 4
    assert rows[0]["amount"] == "-1000.00"
    assert rows[0]["full_name"] == "'=Asha"
    assert {row["method"]: row["amount"] for row in rows[3:]}["cash"] == "1000.00"


async def test_outstanding_by_class(accountant: AsyncClient, records: Records) -> None:
    one = await records.add_student("1", full_name="Asha")
    await records.add_student("2", full_name="Bala")
    paid = await records.add_student("3", full_name="Chitra")
    await records.charge(TERMS)
    await pay(accountant, one, "1000")
    await pay(accountant, paid, "9000.50")
    outstanding = await call(accountant, "GET", "/fees/outstanding")
    assert (outstanding["balance"], outstanding["overdue"]) == ("17001.00", "9000.00")
    [group] = outstanding["classes"]
    assert group["class_name"] == "Class 5"
    assert [(item["full_name"], item["balance"]) for item in group["students"]] == [
        ("Asha", "8000.50"),
        ("Bala", "9000.50"),
    ]
    rows = csv_rows(await accountant.get("/fees/outstanding/export"))
    assert [(row["class"], row["section"], row["overdue"]) for row in rows] == [
        ("Class 5", "A", "4000.00"),
        ("Class 5", "A", "5000.00"),
    ]


# US-4.7


@pytest.fixture
async def parent(world: World, records: Records) -> tuple[AsyncClient, str]:
    guardian = GUARDIAN | {"email": f"parent-{uuid.uuid4().hex[:8]}@example.com"}
    student = await records.add_student("1", guardians=[guardian])
    guardian_id = (await records.student(student))["guardians"][0]["id"]
    await call(records.client, "POST", f"/students/{student}/guardians/{guardian_id}/invite")
    person = Person(guardian["email"], new_client())
    await person.accept(link_token(world.outbox[-1][1]))
    await person.sign_in()
    return person.client, student


async def test_parent_sees_dues_and_downloads_receipts(
    accountant: AsyncClient, records: Records, parent: tuple[AsyncClient, str]
) -> None:
    client, student = parent
    await records.charge(TERMS)
    await concede(records.client, student, reason="Family hardship")
    payment = (await pay(accountant, student, "1000")).json()
    response = await client.get(f"/my/children/{student}/fees")
    shown = response.json()
    first = shown["dues"][0]
    assert (first["instalment"], first["due_on"]) == ("Term 1", "2026-06-10")
    assert (first["concession"], first["paid"], first["balance"]) == (
        "500.00",
        "1000.00",
        "3500.00",
    )
    assert first["overdue"] and not shown["dues"][1]["overdue"]
    assert "hardship" not in response.text and "recorded_by" not in response.text
    receipt = await client.get(f"/my/children/{student}/receipts/{payment['id']}")
    assert receipt.status_code == 200 and "2026-27/00001" in pdf_text(receipt.content)


async def test_parent_cannot_reach_other_children(
    accountant: AsyncClient, records: Records, parent: tuple[AsyncClient, str]
) -> None:
    client, student = parent
    # Another name, because the same guardian would be the same parent.
    other = await records.add_student("2", guardians=[GUARDIAN | {"full_name": "Other Parent"}])
    await records.charge(TERMS)
    payment = (await pay(accountant, other, "1000")).json()
    for path in (
        f"/my/children/{other}/fees",
        f"/my/children/{other}/receipts/{payment['id']}",
        f"/my/children/{student}/receipts/{payment['id']}",
    ):
        assert (await client.get(path)).status_code == 404
    assert (await client.get(f"/fees/students/{student}")).status_code == 403


# Access


async def test_teachers_cannot_open_fees(
    world: World, school: SchoolFixture, records: Records
) -> None:
    student = await records.add_student("1")
    teacher = (await world.hire(school, "teacher")).client
    for path in ("structures", "collection", "outstanding", f"students/{student}"):
        assert (await teacher.get(f"/fees/{path}")).status_code == 403
    assert (await pay(teacher, student, "1")).status_code == 403


async def test_another_school_finds_nothing(
    world: World, accountant: AsyncClient, records: Records
) -> None:
    student = await records.add_student("1")
    structure = await records.charge(TERMS)
    payment = (await pay(accountant, student, "1000")).json()
    await concede(records.client, student)
    shown = await account(accountant, student)
    other = await world.make_school()
    await set_up_records(other)
    client = other.admin.client
    attempts = [
        client.get(f"/fees/students/{student}"),
        client.get(f"/fees/payments/{payment['id']}/receipt"),
        client.post(f"/fees/payments/{payment['id']}/reverse", json={"reason": "x"}),
        client.post(
            f"/fees/concessions/{shown['concessions'][0]['id']}/withdraw", json={"reason": "x"}
        ),
        client.post("/fees/dues", json={"instalment_id": structure["instalments"][0]["id"]}),
        client.post("/fees/structures", json=structure_body(records)),
        pay(client, student, "1"),
        concede(client, student),
    ]
    assert [(await attempt).status_code for attempt in attempts] == [404] * len(attempts)
    assert await call(client, "GET", f"/fees/structures?year_id={records.year}") == []
    assert (await call(client, "GET", "/fees/outstanding"))["classes"] == []
