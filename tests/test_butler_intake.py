import pytest

from agency.butler.decision import FakeJevClient
from agency.butler.intake import ChatIntake, JevIntake, SystemOne
from agency.butler.local_intake import LocalIntake


@pytest.mark.parametrize(
    "message",
    [
        "Calculate the total cost for 12 items at 4 dollars",
        "Remember that the launch date is Friday",
        "Summarise the latest project updates",
        "What favourite colour did I just tell you in this conversation?",
    ],
)
async def test_work_verbs_and_thread_recall_dispatch(message: str) -> None:
    intake = LocalIntake("{}", {"work": "assignment", "clarify": "question"})
    label, confidence = await intake.choose(message, {"work": "assignment", "clarify": "question"})
    assert label == "work"
    assert confidence >= 0.9


@pytest.mark.asyncio
async def test_local_intake_is_offline_and_configurable(monkeypatch):
    monkeypatch.setenv("BUTLER_INTAKE_PROVIDER", "local")
    monkeypatch.setenv("BUTLER_INTAKE_MODEL", "")
    monkeypatch.setenv("BUTLER_INTAKE_THRESHOLD", "0.85")
    monkeypatch.setenv(
        "BUTLER_INTAKE_EXAMPLES", '{"progress":["anything to report"],"work":["do not research"]}'
    )
    intake = ChatIntake.configured()
    assert intake is not None
    for message in (
        "Look into solar energy",
        "Could you investigate the outage?",
        "What causes tides?",
    ):
        assert await intake.answer(message) is None
    for message in (
        "Hey Butler, anything to report?",
        "How are my tasks coming along?",
        "Is the job still running?",
    ):
        assert await intake.answer(message) == "progress"
    for message in ("Do not research", "Don't research anything", "maybe later", "solar energy"):
        assert "Should we" in await intake.answer(message)
    assert "Blacksmith" in await intake.answer("Explain Forge")
    assert "listening" in await intake.answer("You around?")
    assert "welcome" in await intake.answer("Much obliged")
    monkeypatch.setenv("BUTLER_INTAKE_THRESHOLD", "0.99")
    assert "Should we" in await ChatIntake.configured().answer("Look into solar energy")


@pytest.mark.parametrize(
    "examples", ["not-json", "[]", '{"approve":["yes"]}', '{"work":["yes"],"chat":["Yes!"]}']
)
async def test_invalid_examples_cannot_trigger_work(monkeypatch, examples):
    monkeypatch.setenv("BUTLER_INTAKE_PROVIDER", "local")
    monkeypatch.setenv("BUTLER_INTAKE_EXAMPLES", examples)
    assert "Should we" in await ChatIntake.configured().answer("yes")


@pytest.mark.asyncio
async def test_independent_judgments_require_one_clear_choice():
    def judge(state, questions):
        scores = dict.fromkeys(questions, 0.01)
        scores["work"] = 0.96
        if state["message"] == "ambiguous":
            scores["chat"] = 0.9
        return scores

    client = FakeJevClient(judge)
    intake = ChatIntake(JevIntake(client))
    assert await intake.answer("assignment") is None
    assert "Should we" in await intake.answer("ambiguous")
    assert client.calls[0][0] == {"message": "assignment"}


@pytest.mark.asyncio
async def test_swappable_model_and_confidence():
    class LocalModel:
        async def choose(self, message, criteria):
            return message, 0.88

    assert await ChatIntake(LocalModel()).answer("progress") == "progress"
    assert "Should we" in await ChatIntake(LocalModel()).answer("approve")
    assert "Should we" in await ChatIntake(LocalModel(), 0.9).answer("work")


def test_provider_configuration(monkeypatch):
    monkeypatch.setenv("BUTLER_INTAKE_PROVIDER", "none")
    assert ChatIntake.configured() is None
    monkeypatch.setenv("BUTLER_INTAKE_PROVIDER", "systemone")
    monkeypatch.setenv("BUTLER_INTAKE_ENDPOINT", "http://127.0.0.1:9010/choose")
    monkeypatch.setenv("BUTLER_INTAKE_MODEL", "another-model")
    monkeypatch.setenv("BUTLER_INTAKE_KEY_ENV", "HALX_API_KEY")
    assert ChatIntake.configured().model is None
    monkeypatch.setenv("BUTLER_INTAKE_KEY_ENV", "LOCAL_DECISION_KEY")
    monkeypatch.setenv("LOCAL_DECISION_KEY", "fixture")
    model = ChatIntake.configured().model
    assert isinstance(model, SystemOne)
    assert model.model == "another-model"
    monkeypatch.setenv("BUTLER_INTAKE_PROVIDER", "jev")
    assert isinstance(ChatIntake.configured().model, JevIntake)
