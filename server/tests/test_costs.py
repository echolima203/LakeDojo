import json
import time

import pytest

from lakedojo.costs import Used

from .fake_claude import say
from .test_shifu import answer, ask, follow, set_up, shop  # noqa: F401


def costs(client, **query):
    return client.get("/api/costs", params=query).json()


@pytest.mark.parametrize(
    ("used", "dollars"),
    [
        (Used("claude-opus-5-6", 1_000_000, 1_000_000, 1_000_000, 1_000_000), "29.20"),
        (Used("claude-haiku-5-5", 100_000, 0, 0, 0), "0.01"),
        (Used("claude-haiku-5-5", 1, 100_000, 0, 0), "0.0050005"),
        (Used("claude-sonnet-5-20270101", 0, 1_000_000, 0, 0), "0.20"),
        (Used("claude-new", 1_000_000, 0, 0, 0), "5"),
    ],
)
def test_price(used, dollars):
    assert str(used.cost.normalize()) == dollars.rstrip("0").rstrip(".")


def test_costs_by_person_model_and_day(shop, person, claude):  # noqa: F811
    vi = person("vi", "viewer")
    assert vi.get("/api/costs").status_code == 403
    assert costs(shop)["cost"] == 0 and costs(shop)["since"] is None

    claude.usage = {"cache_read_input_tokens": 1_000_000}
    claude.script = [[say("One.")], [say("Two.")]]
    chat, _ = answer(shop, "A secret question")
    set_up(shop, model="claude-haiku-5-5")
    answer(vi, "Hi")
    # Costs stay when the chat is deleted.
    assert shop.delete(f"/api/shifu/chats/{chat}").status_code == 204

    found = costs(shop, zone="Europe/Luxembourg")
    opus, haiku = 0.2 + (400 + 400) / 1e6, 0.05 + (50 + 50) / 1e6
    assert found["questions"] == 2 and found["cost"] == pytest.approx(opus + haiku)
    assert [(p["cost"], p["questions"]) for p in found["people"]] == [
        (pytest.approx(opus), 1),
        (pytest.approx(haiku), 1),
    ]
    assert found["models"][0] == {
        "model": "claude-opus-5-6", "questions": 1, "cost": pytest.approx(opus),
        "read": 100, "read_from_cache": 1_000_000, "written": 20,
    }  # fmt: skip
    assert 28 <= len(found["steps"]) <= 31 and found["steps"][0]["start"].endswith("-01")
    assert sum(step["cost"] for step in found["steps"]) == pytest.approx(found["cost"])
    assert "secret" not in json.dumps(found)

    year = costs(shop, period="year")
    assert len(year["steps"]) == 12 and year["steps"][-1]["cost"] == pytest.approx(found["cost"])
    assert costs(shop, period="last-month")["cost"] == 0
    assert shop.get("/api/costs?zone=Mars").status_code == 422


def test_every_model_that_worked_is_counted(shop, claude):  # noqa: F811
    tokens = {"input_tokens": 100, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    claude.usage = {
        "iterations": [
            {"type": "message", "model": "claude-opus-5-6", "output_tokens": 5, **tokens},
            {"type": "fallback_message", "model": "claude-opus-4-8", "output_tokens": 20, **tokens},
        ]
    }
    claude.script = [[say("Hello.")]]
    answer(shop, "Hi")
    found = costs(shop)
    assert found["questions"] == 1
    assert {m["model"]: m["written"] for m in found["models"]} == {
        "claude-opus-5-6": 5,
        "claude-opus-4-8": 20,
    }


def test_stopped_and_refused_answers_cost_money_too(shop, claude):  # noqa: F811
    claude.pause = 0.02
    claude.script = [[say("word " * 500)]]
    run = ask(shop, "Write a lot").json()["run_id"]
    time.sleep(0.5)
    shop.post(f"/api/shifu/runs/{run}/stop")
    follow(shop, run)
    stopped = costs(shop)
    assert stopped["questions"] == 1 and stopped["models"][0]["read"] == 100
    assert 1 < stopped["models"][0]["written"] < 500
    claude.script = ["refusal"]
    answer(shop, "Hi")
    assert costs(shop)["questions"] == 2
    # Nothing is counted when the API never answered.
    claude.script = [400]
    answer(shop, "Hi")
    assert costs(shop)["questions"] == 2
