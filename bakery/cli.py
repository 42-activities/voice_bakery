"""Talk to the agent in the terminal (text only): python -m bakery.cli [--lang ar] [--caller 0501234567]"""
from __future__ import annotations

import argparse
import json
import sys

from .agent import BakeryAgent
from .db import Database
from .prompts import GREETINGS
from .tools import Toolbox, normalize_uae_phone


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--lang", default="en", choices=sorted(GREETINGS))
    p.add_argument("--caller", help="simulated caller ID")
    p.add_argument("--debug", action="store_true", help="show tool calls")
    a = p.parse_args()

    phone = normalize_uae_phone(a.caller) if a.caller else None
    agent = BakeryAgent(Toolbox(Database(), language=a.lang), caller_phone=phone, language=a.lang)
    print(f"Agent: {GREETINGS[a.lang]}")
    while True:
        try:
            text = input("\nYou: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not text:
            continue
        print("Agent: ", end="", flush=True)
        for ev in agent.respond(text):
            if ev["type"] == "text":
                print(ev["delta"], end="", flush=True)
            elif a.debug and ev["type"] in ("tool_call", "tool_result", "error"):
                payload = ev.get("input") or ev.get("result") or ev.get("message")
                if not isinstance(payload, str):
                    payload = json.dumps(payload, ensure_ascii=False)
                print(f"\n  [{ev['type']} {ev.get('name', '')}] {payload}", file=sys.stderr)
        print()


if __name__ == "__main__":
    main()
