#!/usr/bin/env python3
"""
9Router -> OpenObserve log shipper (v6)

Sumber: tabel `requestDetails` di /root/.9router/db/data.sqlite (read-only).
9Router tidak menulis log naratif ke stdout/journald/file, jadi SQLite adalah
satu-satunya sumber per-request yang persisten.

v6 menambahkan: resolusi nama provider (UUID -> nama node) sehingga log
menampilkan "masb", "Coarena", "freeapi", bukan UUID panjang.
"""

import calendar
import json
import logging
import os
import re
import sqlite3
import sys
import time

import requests

DB_PATH = os.getenv("DB_PATH", "/root/.9router/db/data.sqlite")
STATE_FILE = os.getenv("STATE_FILE", "/root/.9router/db/.oo_shipper_state.json")

OO_URL = os.getenv("OO_URL", "http://100.73.242.195:5080").rstrip("/")
OO_ORG = os.getenv("OO_ORG", "default")
OO_STREAM = os.getenv("OO_STREAM", "router9_events")
OO_USER = os.getenv("OO_USER", "")
OO_PASS = os.getenv("OO_PASS", "")

POLL_SECONDS = int(os.getenv("POLL_SECONDS", "10"))
BATCH_LIMIT = int(os.getenv("BATCH_LIMIT", "200"))
BACKFILL = int(os.getenv("BACKFILL", "20"))

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s",
                    stream=sys.stdout)
log = logging.getLogger("9router-oo")

# node-id / connection-id -> nama manusiawi & prefix & baseUrl
NODE_NAMES = {}
NODE_PREFIX = {}
CONN_INFO = {}      # providerConnections.id -> (name, prefix, baseUrl)


def refresh_node_cache():
    """Muat ulang mapping node/connection. 9router bisa menambah node kapan saja."""
    try:
        con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=10)
        for nid, name, data in con.execute("SELECT id, name, data FROM providerNodes"):
            NODE_NAMES[nid] = name
            try:
                pd = (json.loads(data or "{}") or {})
            except Exception:
                pd = {}
            NODE_PREFIX[nid] = pd.get("prefix") or ""
        for cid, provider, name, data in con.execute(
                "SELECT id, provider, name, data FROM providerConnections"):
            try:
                pd = (json.loads(data or "{}") or {}).get("providerSpecificData") or {}
            except Exception:
                pd = {}
            CONN_INFO[cid] = {
                "name": name or "",
                "prefix": pd.get("prefix") or "",
                "base_url": pd.get("baseUrl") or "",
                "provider": provider,
            }
        con.close()
    except Exception as e:
        log.warning("refresh_node_cache gagal: %s", e)


def connection_meta(provider, connection_id):
    """Ambil label pendek, base_url, dan nama panjang untuk satu request.
    Jika provider adalah OAuth/API bawaan seperti gemini/codex/antigravity/kiro,
    isi base_url standar agar tidak kosong."""
    info = CONN_INFO.get(connection_id) or {}
    if info:
        short = info.get("prefix") or info.get("name") or provider
        b_url = info.get("base_url") or ""
        if not b_url:
            # Fallback based on provider type
            p_lower = (info.get("provider") or provider).lower()
            if "gemini" in p_lower:
                b_url = "https://generativelanguage.googleapis.com/v1beta"
            elif "codex" in p_lower:
                b_url = "https://api.openai.com/v1"
            elif "antigravity" in p_lower or "vertex" in p_lower:
                b_url = "https://us-central1-aiplatform.googleapis.com"
            elif "github" in p_lower:
                b_url = "https://models.github.ai/inference"
        return short, info.get("name") or short, b_url

    # fallback: node table atau direct provider string
    if provider in NODE_NAMES:
        short = NODE_PREFIX.get(provider) or NODE_NAMES[provider]
        return short, NODE_NAMES[provider], ""
    
    # Fallback untuk direct provider string (mis. 'gemini', 'codex', 'antigravity')
    p_lower = provider.lower()
    default_url = ""
    if "gemini" in p_lower:
        default_url = "https://generativelanguage.googleapis.com/v1beta"
    elif "codex" in p_lower:
        default_url = "https://api.openai.com/v1"
    elif "antigravity" in p_lower:
        default_url = "https://us-central1-aiplatform.googleapis.com"
    elif "github" in p_lower:
        default_url = "https://models.github.ai/inference"

    return provider, provider, default_url


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, STATE_FILE)


def parse_nested_json(val, depth=0):
    """Unwrap JSON yang tersimpan sebagai string, bisa bertingkat."""
    if depth > 5 or not val:
        return val
    if isinstance(val, (dict, list)):
        return val
    if isinstance(val, str):
        s = val.strip()
        if s.startswith("{") or s.startswith("["):
            try:
                return parse_nested_json(json.loads(s), depth + 1)
            except Exception:
                return val
    return val


def extract_error(data):
    resp = data.get("response") or {}
    prov = data.get("providerResponse") or {}
    msg, code = "", ""

    for src in (resp, prov):
        if not src:
            continue
        err = src.get("error") if isinstance(src, dict) else src
        err = parse_nested_json(err)
        if isinstance(err, dict):
            inner = err.get("error")
            if isinstance(inner, (dict, str)):
                err = parse_nested_json(inner)
        if isinstance(err, dict):
            code = code or str(err.get("code") or err.get("type") or err.get("status") or "")
            msg = msg or str(err.get("message") or err.get("detail") or "")
        elif isinstance(err, str):
            msg = msg or err

    if msg:
        msg = re.sub(r"\s+", " ", msg).strip()[:600]
        if not code:
            m = re.search(r"\b([45]\d{2})\b", msg)
            if m:
                code = m.group(1)

    return str(code), msg


def iso_to_epoch_ms(ts):
    """ISO8601 UTC -> epoch ms. WAJIB timegm; mktime menggeser +7h dan
    membuat semua query dashboard kosong."""
    try:
        t = (ts or "").replace("Z", "+00:00")
        if "." in t:
            base_s, rest = t.split(".", 1)
            ms = int(re.split(r"[+-]", rest)[0][:3].ljust(3, "0"))
        else:
            base_s = re.split(r"[+-]", t)[0]
            ms = 0
        struct = time.strptime(base_s[:19], "%Y-%m-%dT%H:%M:%S")
        return calendar.timegm(struct) * 1000 + ms
    except Exception:
        return int(time.time() * 1000)


def build_entry(row):
    req_id, ts, provider, model, status, raw = row
    try:
        data = json.loads(raw) if raw else {}
    except Exception:
        data = {}

    lat = data.get("latency") or {}
    tok = data.get("tokens") or {}
    node_id = data.get("connectionId") or ""

    ttft = lat.get("ttft") or 0
    total = lat.get("total") or 0
    pin = tok.get("prompt_tokens") or 0
    pout = tok.get("completion_tokens") or 0
    cached = tok.get("cached_tokens") or 0

    label, long_name, base_url = connection_meta(provider, node_id)
    st = (status or "").lower()
    ok = st in ("success", "ok", "")
    err_code, err_msg = ("", "") if ok else extract_error(data)

    if ok:
        msg = f"[OK] {label}/{model} | {total}ms | in {pin} (cache {cached}) | out {pout}"
    else:
        tag = f"[{err_code}] " if err_code else "[ERROR] "
        msg = f"{tag}{label}/{model} | {err_msg or 'unknown error'}"

    return {
        "_timestamp": iso_to_epoch_ms(ts),
        "request_id": req_id,
        "time": ts,
        "provider": label,
        "provider_name": long_name,
        "provider_id": provider,
        "connection_id": node_id,
        "base_url": base_url,
        "model": model,
        "status": status,
        "level": "info" if ok else "error",
        "error_code": str(err_code),
        "error_detail": err_msg,
        "latency_ttft_ms": int(ttft or 0),
        "latency_total_ms": int(total or 0),
        "prompt_tokens": int(pin or 0),
        "completion_tokens": int(pout or 0),
        "cached_tokens": int(cached or 0),
        "message": msg,
        "source": "9router",
        "host": "osiris-llm-jkt",
    }


def ship(batch):
    url = f"{OO_URL}/api/{OO_ORG}/{OO_STREAM}/_json"
    resp = requests.post(url, json=batch, auth=(OO_USER, OO_PASS), timeout=20)
    # OO bisa balas 200 tapi sebagian record gagal -> jangan majukan cursor
    if resp.status_code in (200, 201):
        try:
            for s in (resp.json().get("status") or []):
                if s.get("failed", 0) > 0:
                    log.error("OO partial ingest failure: %s", s)
                    return None
        except Exception:
            pass
    return resp


def main():
    if not OO_USER or not OO_PASS:
        log.error("OO_USER / OO_PASS belum diset")
        return 1

    refresh_node_cache()
    state = load_state()
    cursor_ts = state.get("timestamp")
    cursor_id = state.get("id", "")
    log.info("shipper v6 start -> %s/%s/%s (nodes=%d)",
             OO_URL, OO_ORG, OO_STREAM, len(NODE_NAMES))

    last_cache = time.time()

    while True:
        try:
            if time.time() - last_cache > 300:
                refresh_node_cache()
                last_cache = time.time()

            con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=10)
            if cursor_ts is None:
                rows = con.execute(
                    "SELECT id, timestamp, provider, model, status, data "
                    "FROM requestDetails ORDER BY timestamp DESC LIMIT ?",
                    (BACKFILL,)).fetchall()
                rows = list(reversed(rows))
            else:
                rows = con.execute(
                    "SELECT id, timestamp, provider, model, status, data "
                    "FROM requestDetails "
                    "WHERE timestamp > ? OR (timestamp = ? AND id > ?) "
                    "ORDER BY timestamp ASC, id ASC LIMIT ?",
                    (cursor_ts, cursor_ts, cursor_id, BATCH_LIMIT)).fetchall()
            con.close()

            if rows:
                batch = [build_entry(r) for r in rows]
                resp = ship(batch)
                if resp is not None and resp.status_code in (200, 201):
                    last = rows[-1]
                    cursor_ts, cursor_id = last[1], last[0]
                    save_state({"timestamp": cursor_ts, "id": cursor_id})
                    errs = sum(1 for b in batch if b["level"] == "error")
                    log.info("shipped %d (errors %d) cursor=%s", len(batch), errs, cursor_id)
                elif resp is not None:
                    log.error("OO reject %s: %s", resp.status_code, resp.text[:300])
        except Exception as e:
            log.error("loop error: %s", e)

        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    sys.exit(main())