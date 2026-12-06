"""The conversational agent: one instance per phone call.

Runs a streaming tool-use loop on the Claude Messages API. Text is yielded as it is
generated so a TTS engine can start speaking the first sentence while the rest is
still being written (the main latency lever for voice).
"""
from __future__ import annotations

import logging
import os
from typing import Any, Iterator, Optional

import anthropic

from . import prompts
from .tools import TOOL_DEFINITIONS, Toolbox

log = logging.getLogger(__name__)

MODEL = os.environ.get("BAKERY_MODEL", "claude-opus-5-5")
# Voice needs fast turns: low effort keeps thinking short. Raise it if quality suffers.
EFFORT = os.environ.get("BAKERY_EFFORT", "low")
MAX_TOOL_ROUNDS = 10  # safety stop for one caller utterance

APOLOGY = {
    "en": "Sorry, I'm having a technical problem. Could you say that again?",
    "ar": "آسفين، عندنا مشكلة تقنية بسيطة. ممكن تعيد كلامك؟",
    "hi": "माफ़ कीजिए, कुछ तकनीकी दिक्कत है। क्या आप दोबारा बोल सकते हैं?",
    "ur": "معاف کیجیے، کچھ تکنیکی مسئلہ ہے۔ کیا آپ دوبارہ بول سکتے ہیں؟",
    "ru": "Извините, у нас небольшая техническая проблема. Повторите, пожалуйста?",
}
DECLINE = {
    "en": "I'm sorry, I can't help with that on this line. I can have a team member call you back.",
    "ar": "آسفين، ما أقدر أساعدك في هذا الطلب. أقدر أخلي أحد من الفريق يتصل فيك.",
    "hi": "माफ़ कीजिए, मैं इसमें मदद नहीं कर सकती। मैं टीम के किसी सदस्य से आपको कॉल करवा सकती हूँ।",
    "ur": "معاف کیجیے، میں اس میں مدد نہیں کر سکتی۔ میں ٹیم کے کسی رکن سے آپ کو کال کروا سکتی ہوں۔",
    "ru": "Извините, с этим я помочь не могу. Могу попросить сотрудника вам перезвонить.",
}

_STATIC_PROMPT = prompts.build_static_prompt()
_TOOLS = [{**t, "eager_input_streaming": True} for t in TOOL_DEFINITIONS]


class BakeryAgent:
    def __init__(
        self,
        toolbox: Toolbox,
        client: Optional[anthropic.Anthropic] = None,
        caller_phone: Optional[str] = None,
        language: Optional[str] = None,
        model: str = MODEL,
        effort: str = EFFORT,
    ):
        self.toolbox = toolbox
        self.client = client or anthropic.Anthropic()
        self.language = language if language in APOLOGY else "en"
        self.model = model
        self.effort = effort
        self.messages: list[dict[str, Any]] = []
        # Frozen for the whole call so the prompt cache stays valid across turns.
        self._system = [
            {"type": "text", "text": _STATIC_PROMPT, "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": prompts.build_call_context(toolbox.now(), caller_phone, language)},
        ]

    # ------------------------------------------------------------------ public
    def respond(self, caller_text: str) -> Iterator[dict]:
        """Handle one caller utterance. Yields events:
        {"type": "text", "delta"}           speakable text, as it streams
        {"type": "tool_call", "name", "input"}
        {"type": "tool_result", "name", "result", "is_error"}
        {"type": "error", "message"}        the turn failed and was rolled back
        """
        checkpoint = len(self.messages)
        self._order_saved = False
        self.messages.append({"role": "user", "content": caller_text})
        try:
            yield from self._run_turn()
        except anthropic.APIConnectionError as e:
            yield from self._fail(checkpoint, f"connection error: {e}")
        except anthropic.RateLimitError as e:
            yield from self._fail(checkpoint, f"rate limited: {e}")
        except anthropic.APIStatusError as e:
            yield from self._fail(checkpoint, f"API error {e.status_code}: {e.message}")
        except _TurnAborted as e:
            yield from self._fail(checkpoint, str(e), text=e.say)

    # ----------------------------------------------------------------- internal
    def _run_turn(self) -> Iterator[dict]:
        json_retries = 0
        rounds = 0
        while True:
            try:
                with self.client.beta.messages.stream(
                    model=self.model,
                    max_tokens=64000,
                    system=self._system,
                    tools=_TOOLS,
                    messages=self.messages,
                    thinking={"type": "adaptive"},
                    output_config={"effort": self.effort},
                    cache_control={"type": "ephemeral"},  # also cache the growing conversation
                    # On a safety-classifier refusal, the API re-runs the turn on a fallback model.
                    betas=["server-side-fallback-2026-07-01"],
                    fallbacks="default",
                ) as stream:
                    for event in stream:
                        if event.type == "text":
                            yield {"type": "text", "delta": event.text}
                    response = stream.get_final_message()
                json_retries = 0
            except ValueError:
                # Eagerly-streamed tool input that could not be parsed at all: re-issue the turn.
                json_retries += 1
                if json_retries > 2:
                    raise _TurnAborted("unparseable tool input three times", APOLOGY[self.language])
                continue

            if response.stop_reason == "refusal":
                raise _TurnAborted("model refused (fallback chain included)", DECLINE[self.language])
            if response.stop_reason == "pause_turn":
                self.messages.append({"role": "assistant", "content": response.content})
                continue

            tool_uses = [b for b in response.content if b.type == "tool_use"]
            if response.stop_reason == "max_tokens" and tool_uses:
                raise _TurnAborted("tool input truncated by max_tokens", APOLOGY[self.language])

            self.messages.append({"role": "assistant", "content": response.content})
            if not tool_uses:
                return  # end_turn: the agent has finished speaking

            rounds += 1
            if rounds > MAX_TOOL_ROUNDS:
                raise _TurnAborted("too many tool rounds in one turn", APOLOGY[self.language])

            results = []
            for block in tool_uses:
                yield {"type": "tool_call", "name": block.name, "input": block.input}
                output, is_error = self.toolbox.run(block.name, block.input)
                log.info("tool %s(%s) -> %s%s", block.name, block.input, "ERROR " if is_error else "", output)
                yield {"type": "tool_result", "name": block.name, "result": output, "is_error": is_error}
                if not is_error and block.name.startswith("place_"):
                    self._order_saved = True
                result = {"type": "tool_result", "tool_use_id": block.id, "content": output}
                if is_error:
                    result["is_error"] = True
                results.append(result)
            self.messages.append({"role": "user", "content": results})

    def _fail(self, checkpoint: int, reason: str, text: Optional[str] = None) -> Iterator[dict]:
        say = text or APOLOGY[self.language]
        if self._order_saved and self.messages[-1]["role"] == "user":
            # An order was already saved this turn: keep that in history so it is never
            # placed twice, and close the turn with what we tell the caller.
            log.warning("turn failed after an order was saved, keeping history: %s", reason)
            self.messages.append({"role": "assistant", "content": say})
        else:
            log.warning("turn failed, rolling back: %s", reason)
            del self.messages[checkpoint:]  # keep history valid; the caller can repeat themselves
        yield {"type": "error", "message": reason}
        yield {"type": "text", "delta": say}


class _TurnAborted(Exception):
    def __init__(self, reason: str, say: str):
        super().__init__(reason)
        self.say = say
