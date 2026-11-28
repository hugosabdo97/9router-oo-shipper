# 9Router -> OpenObserve Log Shipper

A robust, daemonized Python script that monitors 9Router's internal SQLite database and ships per-request operational logs — including quota errors (HTTP 429), model usage, and latency metrics — to OpenObserve.

## Preview

![OpenObserve Log Detail Preview](assets/openobserve-log-detail.jpg)

## Data Flow

```text
   ┌──────────────────────────────────────────────────────────┐
   │  1. UPSTREAM                                             │
   │                                                          │
   │   Client ──HTTP──> 9Router  ──>  provider APIs           │
   │                      │           (gemini, openai-compat) │
   │                      │                                   │
   │                      │ every finished request is         │
   │                      │ persisted as one row              │
   └──────────────────────┼───────────────────────────────────┘
                          ▼
   ┌──────────────────────────────────────────────────────────┐
   │  2. SOURCE OF TRUTH                                      │
   │                                                          │
   │   /root/.9router/db/data.sqlite                          │
   │     ├── requestDetails      (one row per request)        │
   │     └── providerConnections (UUID -> readable name)      │
   │                                                          │
   │   No log files. No stdout. This is the only durable      │
   │   per-request record 9Router produces.                   │
   └──────────────────────┬───────────────────────────────────┘
                          │  poll every POLL_SECONDS (10s)
                          │  read-only, cursor in STATE_FILE
                          ▼
   ┌──────────────────────────────────────────────────────────┐
   │  3. SHIPPER  (router9_oo_shipper.py, systemd)            │
   │                                                          │
   │   read new rows ──> build flat record:                   │
   │       • unwrap nested JSON error payloads                │
   │       • resolve connectionId -> provider label           │
   │       • fill base_url for OAuth providers                │
   │       • split latency / token counters into numbers      │
   │       • convert ISO-8601 -> epoch millis (UTC)           │
   │                                                          │
   │   cursor advances ONLY after OO acknowledges all rows    │
   └──────────────────────┬───────────────────────────────────┘
                          │  HTTP POST JSON batch
                          │  /api/<org>/<stream>/_json
                          ▼
   ┌──────────────────────────────────────────────────────────┐
   │  4. DESTINATION                                          │
   │                                                          │
   │   OpenObserve  ──  org: default  ──  stream: router9_events
   │                                                          │
   │   searchable fields: _timestamp, provider, model,        │
   │   status, error_code, latency_total_ms, prompt_tokens,   │
   │   completion_tokens, cached_tokens, base_url, message    │
   └──────────────────────────────────────────────────────────┘
```

Failure behaviour at each hop:

- **9Router dies** — nothing new lands in SQLite; the shipper idles and ships nothing.
- **Shipper dies** — SQLite keeps accumulating; on restart the saved cursor resumes, so no rows are lost and none are duplicated.
- **OpenObserve rejects a batch** — the cursor stays put and the same rows are retried on the next poll.
- **Timestamp handling wrong** — the stream fills but every dashboard query returns empty, because `_timestamp` falls outside the query window.

## Features

- **SQLite polling** — tails 9Router's internal `requestDetails` table. 9Router writes no narrative logs to `stdout`, `journald`, or files, so SQLite is the only persistent per-request source.
- **Provider resolution** — maps internal node/connection UUIDs to readable provider labels (e.g. `openai-compatible`, `gemini`).
- **Provider-aware `base_url`** — custom OpenAI-compatible nodes carry their own endpoint. Built-in OAuth/API providers (`gemini`, `codex`, `antigravity`, `github`) have no stored URL in the database, so the shipper fills in their well-known API endpoint instead of emitting an empty field.
- **Structured error extraction** — nested `providerResponse` / `response` payloads are recursively unwrapped to surface `error_code` and the full upstream `error_detail` message.
- **Token and latency metrics** — `prompt_tokens`, `completion_tokens`, `cached_tokens`, `latency_ttft_ms`, and `latency_total_ms` are emitted as numeric fields, ready for aggregation.
- **Safe cursor semantics** — the read cursor only advances when OpenObserve acknowledges every record, so partial ingest failures are retried rather than silently dropped.
- **UTC-correct timestamps** — ISO-8601 timestamps are converted with `calendar.timegm()`, so `_timestamp` matches the OpenObserve query window.
- **Daemon ready** — ships with a `systemd` unit for unattended operation.

## Emitted fields

| Field | Type | Description |
| --- | --- | --- |
| `_timestamp` | integer | Event time, epoch milliseconds (UTC). |
| `time` | string | Original ISO-8601 timestamp from 9Router. |
| `request_id` | string | 9Router request identifier. |
| `provider` | string | Short provider label, e.g. `gemini`. |
| `provider_name` | string | Full connection/node name. |
| `provider_id` | string | Raw internal provider identifier. |
| `connection_id` | string | UUID of the provider connection used. |
| `base_url` | string | Upstream API endpoint resolved for the provider. |
| `model` | string | Model name as routed, e.g. `gemini-3-flash-preview`. |
| `status` | string | `success` or `error`. |
| `level` | string | `info` or `error`, for log filtering. |
| `error_code` | string | HTTP/error code extracted from the upstream response (empty on success). |
| `error_detail` | string | Full upstream error message (empty on success). |
| `latency_ttft_ms` | integer | Time to first token, milliseconds. |
| `latency_total_ms` | integer | Total request latency, milliseconds. |
| `prompt_tokens` | integer | Input tokens. |
| `completion_tokens` | integer | Output tokens. |
| `cached_tokens` | integer | Tokens served from prompt cache. |
| `message` | string | One-line human-readable summary. |
| `source` | string | Always `9router`. |
| `host` | string | Host that produced the log. |

Example success line:

```text
[OK] openai-compatible/deepseek-chat | 1053ms | in 1115 (cache 0) | out 251
```

Example error line:

```text
[429] gemini/gemini-3-flash-preview | You exceeded your current quota, please check your plan and billing details...
```

## Requirements

- Python 3.8+
- `requests`

## Setup

### Step 1: Install the script and dependencies

```bash
cp router9_oo_shipper.py /root/router9_oo_shipper.py
pip3 install requests
```

A dedicated virtualenv is recommended so the systemd unit does not depend on an unrelated interpreter:

```bash
python3 -m venv /opt/9router-shipper-venv
/opt/9router-shipper-venv/bin/pip install requests
```

### Step 2: Create the systemd unit

Create `/etc/systemd/system/9router-openobserve-shipper.service`:

```ini
[Unit]
Description=9Router to OpenObserve Log Shipper
After=network.target

[Service]
Type=simple
Environment="DB_PATH=/root/.9router/db/data.sqlite"
Environment="STATE_FILE=/root/.9router/db/.oo_shipper_state.json"
Environment="OO_URL=http://<OPENOBSERVE_HOST>:5080"
Environment="OO_ORG=default"
Environment="OO_STREAM=router9_events"
Environment="OO_USER=<OPENOBSERVE_USER>"
Environment="OO_PASS=<OPENOBSERVE_PASSWORD>"
Environment="POLL_SECONDS=10"
ExecStart=/opt/9router-shipper-venv/bin/python /root/router9_oo_shipper.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

### Step 3: Enable and start

```bash
systemctl daemon-reload
systemctl enable --now 9router-openobserve-shipper
systemctl status 9router-openobserve-shipper --no-pager
```

### Step 4: Verify delivery

Do not trust the shipper's own journal line alone — query the destination:

```bash
curl -s -u "$OO_USER:$OO_PASS" "http://<OPENOBSERVE_HOST>:5080/api/default/streams" \
  | python3 -c "import sys,json; [print(s['name'], s['stats']['doc_num']) for s in json.load(sys.stdin)['list']]"
```

Then search the stream with real epoch-microsecond bounds:

```bash
curl -s -u "$OO_USER:$OO_PASS" \
  -H 'Content-Type: application/json' \
  -X POST "http://<OPENOBSERVE_HOST>:5080/api/default/_search?type=logs" \
  -d '{"query":{"sql":"SELECT provider, model, status, base_url, error_code FROM \"router9_events\" ORDER BY _timestamp DESC LIMIT 5","start_time":'$(( ($(date +%s)-3600)*1000000 ))',"end_time":'$(( ($(date +%s)+3600)*1000000 ))'}}'
```

## Configuration

All configuration is via environment variables.

| Variable | Default | Description |
| --- | --- | --- |
| `DB_PATH` | `/root/.9router/db/data.sqlite` | 9Router SQLite database (opened read-only). |
| `STATE_FILE` | `/root/.9router/db/.oo_shipper_state.json` | Cursor position between restarts. |
| `OO_URL` | `http://127.0.0.1:5080` | OpenObserve base URL. |
| `OO_ORG` | `default` | OpenObserve organization. |
| `OO_STREAM` | `router9_events` | Destination stream. |
| `OO_USER` | *(required)* | OpenObserve user. |
| `OO_PASS` | *(required)* | OpenObserve password. |
| `POLL_SECONDS` | `10` | Poll interval. |
| `BATCH_LIMIT` | `200` | Max records per ingest batch. |
| `BACKFILL` | `20` | Records shipped on first run (no cursor). |

## Gotchas

- **`base_url` may be empty for built-in OAuth providers.** 9Router does not store an endpoint for `gemini`, `codex`, `antigravity`, or `github` connections — only for custom OpenAI-compatible nodes. The shipper falls back to the provider's well-known endpoint; adjust the map in `connection_meta()` if a provider needs a different regional host.
- **Deleting the state file replays the most recent `BACKFILL` records.** Useful for re-shipping after a schema change, but it creates duplicates in OpenObserve.
- **OpenObserve rejects type conflicts rather than coercing.** If you change a field's type, ship to a new stream name instead of mutating the existing one.

## License

MIT
