# voice_bakery

A phone ordering agent prototype for a bakery chain in the UAE. Callers can:

- order ready-made items for **delivery or pickup** (breads, Arabic sweets, cakes, pies)
- order a **custom cake or pie** for a date (size, flavour, filling, tiers, design, message, eggless or sugar-free)
- check an **order's status**, or ask for a **human callback** (complaints, changes, bulk orders)

It speaks **English, Arabic (Gulf), Hindi and Urdu**, and follows the caller when they switch language.
This is the prototype stage: you talk to it in the browser (or the terminal). A phone line can be added later
without changing the agent (see *Next: connecting a phone line*).

## Quick start

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
ant auth login            # or: export ANTHROPIC_API_KEY=sk-ant-...
BAKERY_OPEN_ADMIN=1 .venv/bin/uvicorn bakery.server:app --reload   # open staff page, local only
```

- http://localhost:8000/ is the **call simulator**. Open it in Chrome or Edge, pick a language, press *Start call* and talk.
  Hands-free mode listens again after each reply. You can also type.
- http://localhost:8000/admin is the **staff dashboard**: orders by branch and status, and callback requests. It refreshes every 5 seconds.
- Terminal chat: `.venv/bin/python -m bakery.cli --lang ar --caller 0501234567 --debug`
- Tests (no API calls): `.venv/bin/python -m pytest`

## How it works

```
caller speech ──STT──▶ text ──▶ BakeryAgent (Claude + tools) ──▶ streamed text ──TTS──▶ caller
                                    │
                                    ▼
                    Toolbox: area check · pricing · quotes · orders ──▶ SQLite ──▶ /admin
```

| File | Role |
|---|---|
| `bakery/catalog.py` | Loads the business data: `bakery/data/catalog.json` if present (currently **Katrina Sweets & Confectionery**, built from katrina.ae by `scripts/build_katrina_catalog.py`), else built-in sample data. Tests always use the sample (`tests/sample_catalog.py`). |
| `bakery/prompts.py` | The system prompt (voice style, languages, rules), built from the catalog, plus greetings |
| `bakery/tools.py` | The 7 tools the agent calls. All prices, fees, lead times and rules are computed here, never by the model |
| `bakery/agent.py` | One agent per call: a streaming tool-use loop on the Claude API |
| `bakery/db.py` | SQLite orders and callbacks |
| `bakery/server.py` | FastAPI: call API (NDJSON streaming), staff API, the two pages |

**Demo notice.** The catalog's `demo_notice` (or `BAKERY_DEMO_NOTICE`) shows a banner on the call page and makes the agent say it's a demo if a caller asks. Keep it while the page uses a real bakery's name without being its official channel.

**Known gaps in the Katrina data:** the site publishes no delivery fees (the agent says the team confirms the fee) and no payment methods; per-district minimum orders are not used because they conflict with the FAQ.

Design choices:

- **The model never does the money math.** It collects details and calls `price_items` / `quote_custom_order`.
  Orders are saved only with `caller_confirmed=true`, after a full read-back.
- **Low latency for voice.** Replies stream token by token, and the browser speaks each sentence as soon as it is complete.
  The menu and branches are in the (prompt-cached) system prompt, so common questions need no tool call.
  The model is `claude-opus-5-5` at `effort=low`.
- **Safety.** Server-side refusal fallback (`fallbacks: "default"`) is on. Every tool input is validated with pydantic.
  If an API call fails, the turn is rolled back so the caller can just repeat themselves. If an order was already saved in that turn, the history is kept so the order can't be placed twice.

**Voice.** With `ELEVENLABS_API_KEY` and `ELEVENLABS_VOICE_ID` set, the agent speaks with an ElevenLabs neural voice
(`bakery/tts.py`, model `eleven_v4_turbo`, which covers English, Arabic, Hindi and Urdu). The server fetches audio sentence by
sentence and streams it to the page, so the key never reaches the browser; per-call and daily character limits apply.
Without them, the page falls back to the browser's built-in voice.

Settings (environment variables): `BAKERY_NAME`, `BAKERY_DB` (default `bakery.db`), `BAKERY_MODEL` (default `claude-opus-5-5`),
`BAKERY_EFFORT` (default `low`; try `medium` if it makes mistakes on complex custom orders).

## Deploying (bakery.naurzalinov.me)

The app runs in Docker on `127.0.0.1:8010` behind the server's nginx, with a Let's Encrypt certificate.
On the public internet it is protected like this (`bakery/security.py`):

- **Staff pages and APIs** need HTTP Basic auth (`staff` / `STAFF_PASSWORD`). With no password set they are disabled.
- **Starting a call** needs `DEMO_ACCESS_CODE`. Share invite links like `https://bakery.naurzalinov.me/?code=...`.
- **Spend limits**: calls and turns per IP per hour, turns per call, and a global daily turn cap. All are set in `.env`.

Live at **https://bakery.naurzalinov.me**. On the server the app is a git clone of this repo with its own `.env`
(never committed), the container listens on `127.0.0.1:8010`, and certbot renews the certificate automatically.

### CI/CD (GitHub Actions, `.github/workflows/ci-cd.yml`)

- **CI**, on every push and pull request: the tests and a Docker build.
- **CD**, on every push to `main` that passes CI: GitHub connects over SSH with a deploy key that the server
  restricts to one command, `deploy/remote-deploy.sh`. That script pulls `main`, rebuilds, waits for `/healthz`,
  and rolls back to the previous commit if the new version is unhealthy. A key that leaked could only redeploy `main`.

Repository secrets: `DEPLOY_SSH_KEY` (private deploy key), `DEPLOY_HOST`, `DEPLOY_USER`, `DEPLOY_KNOWN_HOSTS`
(output of `ssh-keyscan -t ed25519 <host>`). On the server, the deploy key's line in `~/.ssh/authorized_keys` is:

```
command="/path/to/voice_bakery/deploy/remote-deploy.sh",no-port-forwarding,no-agent-forwarding,no-X11-forwarding,no-pty ssh-ed25519 AAAA... github-deploy
```

On the server: logs with `docker compose logs -f`, deploy history in `deploy.log`, login and access code with
`grep -E "STAFF_PASSWORD|DEMO_ACCESS_CODE" .env`. For a fresh server, `deploy/install.sh` does the whole setup (it needs sudo).
Orders live in the `bakery-data` Docker volume. Back it up, because it holds customer data.

## Next: connecting a phone line

The agent works on text in and text out, so telephony is a transport layer around `BakeryAgent.respond()`:

1. **UAE number + call audio.** Twilio (or a local carrier via SIP) streams call audio over a WebSocket (Twilio Media Streams).
2. **Speech-to-text** with good Gulf Arabic, Hindi and Urdu support and language auto-detection, for example Deepgram, Google Chirp, Azure Speech or ElevenLabs Scribe.
   Use its end-of-utterance detection to decide when to call `respond()`.
3. **Text-to-speech**: neural voices for `ar-AE`, `hi-IN`, `ur-PK` and English, streamed back sentence by sentence (the same chunking `call.html` does).
4. **Barge-in**: stop TTS when the caller starts speaking.
5. Send the payment-link SMS and the order confirmation SMS or WhatsApp (currently only promised in the tool result).

Before production you also need: real staff accounts instead of one shared password, Postgres instead of SQLite,
sessions shared across server instances instead of in memory, call recording and consent messaging, PDPL-compliant data retention,
and an eval set of real call transcripts in each language.
