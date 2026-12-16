"""U02 transcript contract: server order, calculator card data, owner attribution.

The React transcript renders whatever these endpoints report, so the
contract is asserted at the API level: the server's row order is
authoritative when a turn's two rows share one timestamp, a calculator
owner message is backed by a typed verification receipt, and executor
provenance exists only on agent/butler response rows.
"""

from __future__ import annotations

import asyncio
import sqlite3

from agency.admission.calculator_verification import canonical_message
from tests.test_owner_pilot_api import api as api_fixture
from tests.test_owner_pilot_api import concrete  # noqa: F401 -- fixture dependency

api = api_fixture


async def wait_done(client, task_id):
    async with asyncio.timeout(10):
        while True:
            response = await client.get(f"/api/pilot/tasks/{task_id}")
            assert response.status_code == 200, response.text
            view = response.json()
            if view["state"] not in {"ADMITTED", "RUNNING"}:
                return view
            await asyncio.sleep(0.005)


async def new_thread(client, request_id: str, title: str) -> str:
    created = await client.post(
        "/api/pilot/threads", json={"request_id": request_id, "title": title}
    )
    assert created.status_code in (200, 201), created.text
    return created.json()["thread"]["id"]


async def read_messages(client, thread_id: str) -> list[dict]:
    response = await client.get(f"/api/pilot/threads/{thread_id}/messages")
    assert response.status_code == 200, response.text
    return response.json()["messages"]


async def submit_turn(client, thread_id: str, request_id: str, message: str) -> dict:
    accepted = await client.post(
        "/api/pilot/tasks",
        json={"request_id": request_id, "thread_id": thread_id, "message": message},
    )
    assert accepted.status_code == 202, accepted.text
    return await wait_done(client, accepted.json()["task_id"])


async def test_owner_before_assistant_when_timestamps_tie_and_ids_invert(api):
    client, c, _app = api
    thread_id = await new_thread(client, "order-thread", "Order")
    c["replies"][:] = ['{"final":"answer"}']
    await submit_turn(client, thread_id, "order-1", "question")

    messages = await read_messages(client, thread_id)
    assert [row["role"] for row in messages] == ["user", "assistant"]
    user, assistant = messages
    # commit_turn writes one created_at for both rows of a turn.
    assert user["created_at"] == assistant["created_at"]

    # Rename the stored IDs so a client sort by (created_at, id) would put the
    # answer before the question. The server reads by rowid, so its order must
    # not change; this is the exact tie-break the transcript must not redo.
    connection = sqlite3.connect(c["store"]._db_path)
    try:
        connection.execute(
            "UPDATE thread_messages SET id=? WHERE id=?", ("f" * 32, user["id"])
        )
        connection.execute(
            "UPDATE thread_messages SET id=? WHERE id=?", ("0" * 32, assistant["id"])
        )
        connection.commit()
    finally:
        connection.close()

    renamed = await read_messages(client, thread_id)
    assert [row["role"] for row in renamed] == ["user", "assistant"]
    by_sort = sorted(renamed, key=lambda row: (row["created_at"], row["id"]))
    assert [row["role"] for row in by_sort] == ["assistant", "user"]


async def test_calculator_owner_prompt_is_backed_by_a_typed_receipt(api):
    client, c, _app = api
    thread_id = await new_thread(client, "calc-thread", "Calculation")
    c["replies"][:] = [
        '{"action":{"name":"calculator","args":{"expression":"2+3"}}}',
        '{"final":"5"}',
    ]
    # A linked owner turn (the /tasks admission path) whose message is the
    # canonical calculator prompt: exactly what the transcript receives.
    result = await submit_turn(client, thread_id, "calc-1", canonical_message("2+3"))
    task_id = result["task_id"]
    assert result["state"] == "COMPLETED", result

    check = await client.get(f"/api/pilot/tasks/{task_id}/verification")
    assert check.status_code == 200, check.text
    view = check.json()
    receipt = view["receipt"]
    # Exactly the typed fields the CalculationCard renders come from here.
    assert view["task_id"] == task_id and view["execution_state"]
    assert receipt["schema_version"] == "calculator.v1"
    assert receipt["method"] == "bounded_integer_arithmetic/v1"
    assert receipt["task_id"] == task_id
    assert receipt["expression"] == "2+3"
    assert receipt["expected"] == "5"
    assert receipt["observed"] == "5"
    assert receipt["status"] == "passed"
    assert receipt["criteria_sha256"] and receipt["output_sha256"]

    messages = await read_messages(client, thread_id)
    owner_row = next(row for row in messages if row["role"] == "user")
    assert owner_row["task_id"] == receipt["task_id"]
    # The stored owner content is the internal prompt; only the card replaces it.
    assert owner_row["content"].startswith("[agency:calculator.v1]")


async def test_marker_looking_message_without_receipt_stays_plain(api):
    client, c, _app = api
    thread_id = await new_thread(client, "marker-thread", "Marker")
    c["replies"][:] = ['{"final":"not a calculation"}']
    marker = "[agency:calculator.v1]\nexpression=2+3"
    result = await submit_turn(client, thread_id, "marker-1", marker)
    assert result["state"] == "COMPLETED", result

    view = (await client.get(f"/api/pilot/tasks/{result['task_id']}/verification")).json()
    assert view["receipt"] is None
    owner_row = next(
        row for row in await read_messages(client, thread_id) if row["role"] == "user"
    )
    assert owner_row["content"] == marker


async def test_owner_rows_carry_no_executor_attribution(api):
    client, c, _app = api
    thread_id = await new_thread(client, "attr-thread", "Attribution")
    c["replies"][:] = ['{"final":"handled"}']
    await submit_turn(client, thread_id, "attr-1", "hello")

    owner_row, assistant_row = await read_messages(client, thread_id)
    assert owner_row["author_kind"] == "owner"
    assert "executor_kind" not in owner_row and "executor_agent_id" not in owner_row
    # Agent/butler response rows keep the honest executor provenance.
    assert assistant_row["author_kind"] == "butler"
    assert assistant_row["executor_kind"] == "butler"
    assert assistant_row["executor_agent_id"] is None
