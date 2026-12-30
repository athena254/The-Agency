import pytest

from agency.butler.decision import FakeJevClient
from agency.butler.intake import ChatIntake, JevIntake, SystemOne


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
