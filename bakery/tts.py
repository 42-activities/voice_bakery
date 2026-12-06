"""Neural text-to-speech through ElevenLabs, proxied by our server.

The browser sends one sentence at a time; we stream back MP3 audio. The API key stays
on the server. Without ELEVENLABS_API_KEY and ELEVENLABS_VOICE_ID the call page falls
back to the browser's built-in voice.
"""
from __future__ import annotations

import os
import time
from typing import Optional

import httpx

API_KEY = os.environ.get("ELEVENLABS_API_KEY", "")
VOICE_ID = os.environ.get("ELEVENLABS_VOICE_ID", "")
# Low-latency model for voice agents, 90+ languages (incl. Arabic, Hindi, Urdu).
MODEL = os.environ.get("ELEVENLABS_MODEL", "eleven_v4_turbo")
OUTPUT_FORMAT = os.environ.get("ELEVENLABS_OUTPUT_FORMAT", "mp3_44100_64")
BASE_URL = os.environ.get("ELEVENLABS_BASE_URL", "https://api.elevenlabs.io")

MAX_CHARS_PER_REQUEST = 500
LANG_CODES = {"en": "en", "ar": "ar", "hi": "hi", "ur": "ur", "ru": "ru"}  # ISO 639-1

_client = httpx.Client(timeout=httpx.Timeout(20.0, connect=5.0))


def enabled() -> bool:
    return bool(API_KEY and VOICE_ID)


class TTSError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status

    @property
    def quota(self) -> bool:  # out of characters or plan limits: retrying won't help
        return self.status == 402 or "quota" in str(self).lower()

    @property
    def permanent(self) -> bool:  # bad key, voice not allowed, quota: retrying won't help
        return self.quota or (400 <= self.status < 500 and self.status != 429)


RETRY_DELAYS = (0.4, 1.0, 2.0)  # free plans allow ~2 concurrent requests; a 429 usually clears quickly


def stream(text: str, lang: Optional[str] = None, previous_text: Optional[str] = None) -> httpx.Response:
    """Start a streaming TTS request. The caller must close the returned response."""
    body: dict = {
        "text": text,
        "model_id": MODEL,
        # a little expressive variation without drifting; normal speed
        "voice_settings": {"stability": 0.45, "similarity_boost": 0.75, "style": 0.0,
                           "use_speaker_boost": True, "speed": 1.0},
    }
    if lang in LANG_CODES and not MODEL.startswith("eleven_multilingual"):
        body["language_code"] = LANG_CODES[lang]
    if previous_text:
        body["previous_text"] = previous_text[-300:]  # smoother intonation across sentences
    req = _client.build_request(
        "POST", f"{BASE_URL}/v1/text-to-speech/{VOICE_ID}/stream",
        params={"output_format": OUTPUT_FORMAT},
        headers={"xi-api-key": API_KEY, "accept": "audio/mpeg"},
        json=body,
    )
    for attempt in range(len(RETRY_DELAYS) + 1):
        resp = _client.send(req, stream=True)
        if resp.status_code == 200:
            return resp
        detail = resp.read()[:300].decode("utf-8", "replace")
        resp.close()
        err = TTSError(f"ElevenLabs {resp.status_code}: {detail}", resp.status_code)
        if err.permanent or attempt == len(RETRY_DELAYS):
            raise err
        time.sleep(RETRY_DELAYS[attempt])
    raise err  # unreachable
