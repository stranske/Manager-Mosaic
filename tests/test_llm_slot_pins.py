"""Regression checks for the consumer-owned model pins."""

import json
from pathlib import Path

CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "llm_slots.json"


def test_openai_slot_pins_gpt_5_5() -> None:
    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    slot = config["slots"][0]

    assert slot["provider"] == "openai"
    assert slot["model"] == "gpt-5.5"


def test_anthropic_slot_pins_claude_sonnet_5_6() -> None:
    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    slot = config["slots"][1]

    assert slot["provider"] == "anthropic"
    assert slot["model"] == "claude-sonnet-5-6"


def test_no_slot_pins_gpt_5_4() -> None:
    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    for index, slot in enumerate(config["slots"]):
        assert slot.get("model") != "gpt-5.4", f"slots[{index}] pins gpt-5.4"


def test_config_has_no_unmarked_gpt_5_4_mentions() -> None:
    lines = CONFIG_PATH.read_text(encoding="utf-8").splitlines()
    unmarked_mentions = [
        number
        for number, line in enumerate(lines, start=1)
        if "gpt-5.4" in line and "model-pin: not-a-pin" not in line
    ]

    assert not unmarked_mentions, f"Unmarked gpt-5.4 mentions on lines {unmarked_mentions}"


def test_config_has_no_unmarked_claude_sonnet_5_5_mentions() -> None:
    lines = CONFIG_PATH.read_text(encoding="utf-8").splitlines()
    unmarked_mentions = [
        number
        for number, line in enumerate(lines, start=1)
        if "claude-sonnet-5-5" in line and "model-pin: not-a-pin" not in line
    ]

    assert (
        not unmarked_mentions
    ), f"Unmarked claude-sonnet-5-5 mentions on lines {unmarked_mentions}"
