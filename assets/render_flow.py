#!/usr/bin/env python3
"""Render the 9Router -> OpenObserve data-flow diagram as a PNG.

Layout is deterministic: every card is auto-sized from its own content, the
vertical gap between cards is a constant, and all text is placed with PIL
anchors so nothing can drift or overflow.

Ponytail: PIL primitives only, no SVG renderer needed.
Ceiling: static bitmap. Swap to cairosvg/SVG if a vector is ever required.
"""
from PIL import Image, ImageDraw, ImageFont

W, PAD = 1500, 80
BG, CARD, GRID = (2, 6, 23), (15, 23, 42), (26, 36, 56)
WHITE, MUTED, DIM = (248, 250, 252), (148, 163, 184), (100, 116, 139)
CYAN, EMERALD, VIOLET, AMBER, ROSE = (
    (34, 211, 238), (52, 211, 153), (167, 139, 250), (251, 191, 36), (251, 113, 133)
)

FONTS = {
    "bold": ["/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
             "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf"],
    "reg": ["/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf"],
}


def load(kind, size):
    for path in FONTS[kind]:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


F_TITLE, F_SUB = load("bold", 40), load("reg", 20)
F_STAGE, F_NAME = load("bold", 21), load("bold", 26)
F_BODY, F_SMALL = load("reg", 18), load("reg", 15)

LH_BODY, LH_SMALL = 34, 26          # line pitch
GAP_AFTER_LINE = 10
CARD_PAD_TOP, CARD_PAD_BOT = 26, 32
BADGE, TITLE_GAP = 46, 22
COL_LABEL, COL_DESC = 40, 200        # x offsets inside a card

# row kinds -> (x offset, colour, font, line pitch)
K_IN = (COL_LABEL, WHITE, F_BODY, LH_BODY)      # intro line
K_KV = (COL_LABEL, MUTED, F_BODY, LH_BODY)      # key/value
K_SUB = (COL_DESC, DIM, F_SMALL, LH_SMALL)      # continuation, indented
K_NOTE = (COL_LABEL, ROSE, F_BODY, LH_BODY)     # warning
K_GAP = None

STAGES = [
    (None, CYAN, "UPSTREAM", [
        ("in", "Client  ──HTTP──>  9Router  ──routing──>  provider APIs"),
        ("sub_abs", "gemini    codex    antigravity    openai-compatible nodes"),
        ("gap",),
        ("kv", "9Router writes no log file and no stdout line."),
        ("kv", "Each finished request is persisted as exactly one row."),
    ]),
    ("one row per request", VIOLET, "SOURCE OF TRUTH  ──  SQLite", [
        ("in", "/root/.9router/db/data.sqlite      (opened read-only)"),
        ("gap",),
        ("kv", "requestDetails        id  timestamp  provider  model"),
        ("sub", "connectionId  status  data(JSON)"),
        ("kv", "providerConnections   internal UUID  ──>  readable label"),
        ("gap",),
        ("sub_abs", "data(JSON) carries:  latency{}  tokens{}  request{}"),
        ("sub_abs", "providerRequest{}  providerResponse{}  response{}"),
    ]),
    ("poll every 10s", EMERALD, "SHIPPER  ──  router9_oo_shipper.py  (systemd)", [
        ("in", "read new rows  ──>  build one flat record per request"),
        ("gap",),
        ("kv", "unwrap      nested providerResponse / response JSON"),
        ("sub", "→  error_code,  error_detail"),
        ("kv", "resolve     connectionId  →  provider label + provider_name"),
        ("kv", "fill        base_url for gemini / codex / antigravity / github"),
        ("sub", "which store no endpoint in the database"),
        ("kv", "split       latency.ttft / total,  tokens.prompt / completion / cached"),
        ("sub", "→  plain integer fields"),
        ("kv", "convert     ISO-8601  →  epoch millis via calendar.timegm()"),
        ("gap",),
        ("note", "cursor in STATE_FILE advances ONLY after OpenObserve"),
        ("note", "acknowledges every row in the batch — no silent drops"),
    ]),
    ("HTTP POST JSON batch", AMBER, "DESTINATION  ──  OpenObserve", [
        ("in", "POST  /api/default/router9_events/_json"),
        ("gap",),
        ("kv", "searchable   _timestamp   provider   provider_name   model"),
        ("sub_abs", "status   level   error_code   error_detail"),
        ("sub_abs", "latency_ttft_ms   latency_total_ms   base_url"),
        ("sub_abs", "prompt_tokens   completion_tokens   cached_tokens"),
        ("sub_abs", "request_id   connection_id   message   host"),
    ]),
]

CARD_X0, CARD_X1 = PAD, W - PAD
CARD_W = CARD_X1 - CARD_X0
ARROW_GAP = 104
HEADER_H = 176


def row_metrics(kind):
    if kind == "gap":
        return None
    if kind == "in":
        return COL_LABEL, WHITE, F_BODY, LH_BODY
    if kind == "kv":
        return COL_LABEL, MUTED, F_BODY, LH_BODY
    if kind == "note":
        return COL_LABEL, ROSE, F_BODY, LH_BODY
    if kind == "sub":
        return COL_DESC, DIM, F_SMALL, LH_SMALL
    if kind == "sub_abs":
        return COL_LABEL, DIM, F_SMALL, LH_SMALL
    raise ValueError(kind)


def content_height(rows):
    h = 0
    for kind, *_ in rows:
        if kind == "gap":
            h += 18
        else:
            h += row_metrics(kind)[3] + GAP_AFTER_LINE
    return h - GAP_AFTER_LINE


# ---- pre-compute total canvas height so nothing is ever clipped ------------
def card_height(rows):
    return CARD_PAD_TOP + BADGE + TITLE_GAP + content_height(rows) + CARD_PAD_BOT


TOTAL_H = HEADER_H + sum(card_height(s[3]) for s in STAGES) + ARROW_GAP * (len(STAGES) - 1) + 210

img = Image.new("RGB", (W, TOTAL_H), BG)
d = ImageDraw.Draw(img)

for x in range(0, W, 40):
    d.line([(x, 0), (x, TOTAL_H)], fill=GRID, width=1)
for y in range(0, TOTAL_H, 40):
    d.line([(0, y), (W, y)], fill=GRID, width=1)

# ---- header ---------------------------------------------------------------
d.ellipse([PAD, 62, PAD + 18, 80], fill=CYAN)
d.text((PAD + 38, 52), "9Router  →  OpenObserve  Log Pipeline", font=F_TITLE, fill=WHITE)
d.text((PAD + 40, 106), "Per-request observability from a SQLite-only gateway", font=F_SUB, fill=MUTED)
d.line([(PAD, 156), (W - PAD, 156)], fill=GRID, width=2)

y = HEADER_H


def draw_card(y, accent, title, rows, number):
    h = card_height(rows)
    d.rounded_rectangle([CARD_X0, y, CARD_X1, y + h], radius=14, fill=CARD, outline=accent, width=2)
    d.rounded_rectangle([CARD_X0, y + 2, CARD_X0 + 6, y + h - 2], radius=3, fill=accent)

    cy = y + CARD_PAD_TOP + BADGE / 2
    d.rounded_rectangle([CARD_X0 + 30, cy - BADGE / 2, CARD_X0 + 30 + BADGE, cy + BADGE / 2],
                        radius=10, fill=accent)
    d.text((CARD_X0 + 30 + BADGE / 2, cy), str(number), font=F_STAGE, fill=BG, anchor="mm")
    d.text((CARD_X0 + 30 + BADGE + 24, cy), title, font=F_NAME, fill=WHITE, anchor="lm")

    ty = y + CARD_PAD_TOP + BADGE + TITLE_GAP
    for kind, *rest in rows:
        if kind == "gap":
            ty += 18
            continue
        dx, colour, font, pitch = row_metrics(kind)
        d.text((CARD_X0 + dx, ty + pitch / 2), rest[0], font=font, fill=colour, anchor="lm")
        ty += pitch + GAP_AFTER_LINE
    return h


def draw_arrow(y_from, y_to, label, colour):
    cx = CARD_X0 + 120
    d.line([(cx, y_from + 14), (cx, y_to - 16)], fill=colour, width=3)
    d.polygon([(cx - 12, y_to - 18), (cx + 12, y_to - 18), (cx, y_to)], fill=colour)
    if label:
        tw = d.textlength(label, font=F_SMALL)
        bx = cx + 28
        d.rectangle([bx - 8, y_from + 24, bx + tw + 10, y_from + 52], fill=BG)
        d.text((bx, y_from + 38), label, font=F_SMALL, fill=colour, anchor="lm")


prev = None
for i, (label, accent, title, rows) in enumerate(STAGES):
    if prev is not None:
        draw_arrow(y, y + ARROW_GAP, prev[0], prev[1])
        y += ARROW_GAP
    y += draw_card(y, accent, title, rows, i + 1)
    prev = (label, accent)

# ---- footer ---------------------------------------------------------------
fy = y + 56
d.line([(PAD, fy), (W - PAD, fy)], fill=GRID, width=2)
d.text((PAD, fy + 28), "FAILURE BEHAVIOUR", font=F_STAGE, fill=WHITE, anchor="lm")
d.text((PAD, fy + 76),
       "9Router down  →  nothing new in SQLite        shipper down  →  SQLite queues, cursor resumes on restart",
       font=F_SMALL, fill=MUTED, anchor="lm")
d.text((PAD, fy + 106),
       "OpenObserve rejects a batch  →  cursor holds, rows retried      wrong timestamp  →  stream fills, queries stay empty",
       font=F_SMALL, fill=MUTED, anchor="lm")

out = "/root/router9-oo-shipper/assets/data-flow.png"
img.crop((0, 0, W, fy + 140)).save(out, "PNG", optimize=True)
print("wrote", out, img.crop((0, 0, W, fy + 140)).size)
