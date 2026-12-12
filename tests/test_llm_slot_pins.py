"""Regression checks for the consumer-owned model pins."""

import json
from pathlib import Path


def test_openai_slot_pins_gpt_5_5() -> None:
    config_path = Path(__file__).resolve().parents[1] / "config" / "llm_slots.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    slot = config["slots"][0]

    assert slot["provider"] == "openai"
    assert slot["model"] == "gpt-5.5"
