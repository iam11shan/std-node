# -*- coding: utf-8 -*-
"""客户本机上的管理页、接口秘钥和原文缓存。"""
import hashlib
import hmac
import io
import json
import os
import secrets
import sqlite3
import time
import urllib.error
import urllib.request
import zipfile
from datetime import date
from pathlib import Path
from urllib.parse import urlencode

import std_api

LIBS = (
    {"id": "water", "name": "排放与环境质量", "file": "water_std.sqlite", "corpora": ("排放", "环境质量")},
    {"id": "food", "name": "食品", "file": "food_std.sqlite", "corpora": ("食品",)},
    {"id": "cosmetic", "name": "化妆品", "file": "cosmetic_std.sqlite", "corpora": ("化妆品",)},
    {"id": "eee", "name": "电子电器", "file": "eee_std.sqlite", "corpora": ("电子电器",)},
    {"id": "fire", "name": "消防", "file": "fire_std.sqlite", "corpora": ("消防",)},
)
LIB_BY_ID = {item["id"]: item for item in LIBS}
FILES = {item["id"]: item["file"] for item in LIBS}
LIB_CORPUS = {item["id"]: item["corpora"] for item in LIBS}
CORPUS_LIB = {corpus: item["id"] for item in LIBS for corpus in item["corpora"]}
PURCHASE = "请在购买时的下单页下单。型号有更新一年、更新三年、更新五年，到期后买续费包。本机页面不能付款。"
STATUS = {"partial": "部分拆条", "downloaded": "已下载未提取", "extracted": "已提取", "cataloged": "已编目"}
CALL_PATHS = ("/api/health", "/api/catalog", "/api/manifest", "/api/lookup", "/api/document", "/api/check")
CALL_CODES = ("200", "400", "401", "403", "404", "409")
SHOW = (
    ("doc_no", "标准"),
    ("article", "条文"),
    ("pollutant", "项目"),
    ("item", "项目"),
    ("food", "食品"),
    ("condition", "条件"),
    ("column_label", "条件"),
    ("monitor_at", "位置"),
    ("operator", "比较"),
    ("value_num", "数值"),
    ("value_text", "措辞"),
    ("unit", "单位"),
    ("limit", "限值"),
    ("page_no", "页"),
    ("validity", "效力"),
)
RULE_TABLES = (
    ("limits", "限值"),
    ("clauses", "条款"),
    ("ingredients", "成分"),
    ("substances", "物质"),
    ("additive_uses", "添加剂"),
    ("flavorings", "香料"),
    ("processing_aids", "加工助剂"),
    ("pesticide_mrls", "农药残留"),
    ("label_items", "标签"),
)
PAGE_SIZE = 10
EXAMPLES = (
    ("排放", "氨氮"),
    ("环境质量", "铅"),
    ("食品", "铅"),
    ("化妆品", "硫柳汞"),
    ("电子电器", "铅"),
    ("消防", "灭火器"),
)


def esc(value):
    return (
        str(value if value is not None else "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("%", "&#37;")
    )


def safe_pdf_name(name):
    if not name or "/" in name or "\\" in name or ".." in name:
        return ""
    cleaned = name.strip()
    for ch in cleaned:
        if not (ch.isalnum() or ch in "._-"):
            return ""
    return cleaned


def connect(folder):
    folder.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(folder / "local.sqlite")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE IF NOT EXISTS api_keys (
           id INTEGER PRIMARY KEY,
           name TEXT,
           token TEXT UNIQUE,
           created_at TEXT,
           last_used_at TEXT,
           revoked INTEGER NOT NULL DEFAULT 0)"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS calls (
           id INTEGER PRIMARY KEY,
           key_id INTEGER,
           at TEXT,
           path TEXT,
           summary TEXT,
           code INTEGER)"""
    )
    conn.commit()
    return conn


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def valid_subscription_token(token):
    token = (token or "").strip()
    if len(token) != 28 or not token.startswith("STD-"):
        return ""
    rest = token[4:]
    if any(ch not in "0123456789abcdef" for ch in rest):
        return ""
    return token


def extra_key_path(folder):
    return Path(folder) / "extra_keys.json"


def load_extra_keys(folder):
    path = extra_key_path(folder)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    found = []
    for item in data if isinstance(data, list) else []:
        token = valid_subscription_token(item if isinstance(item, str) else "")
        if token and token not in found:
            found.append(token)
    return found[:20]


def save_extra_keys(folder, tokens):
    path = extra_key_path(folder)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(tokens[:20], ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def add_extra_key(folder, token, primary=""):
    token = valid_subscription_token(token)
    if not token:
        return "秘钥格式不对"
    if token == (primary or "").strip():
        return "这把已经是当前订购秘钥"
    found = load_extra_keys(folder)
    if token in found:
        return ""
    if len(found) >= 20:
        return "加购秘钥最多 20 把"
    found.append(token)
    save_extra_keys(folder, found)
    return ""


def remove_extra_key(folder, tail):
    tail = (tail or "").strip().lower()
    if len(tail) != 4:
        return
    found = [token for token in load_extra_keys(folder) if token[-4:] != tail]
    save_extra_keys(folder, found)


def mask_token(token):
    token = token or ""
    if len(token) < 8:
        return ""
    return token[:4] + "…" + token[-4:]


def library_stats(path):
    path = Path(path)
    if not path.is_file():
        return None
    conn = sqlite3.connect(path)
    try:
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        standards = conn.execute("SELECT COUNT(*) FROM standards").fetchone()[0] if "standards" in names else 0
        parts = []
        for table, label in RULE_TABLES:
            if table not in names:
                continue
            count = conn.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]
            if count:
                parts.append({"label": label, "n": count})
        return {"standards": standards, "parts": parts}
    finally:
        conn.close()


def stats_from_catalog(item):
    raw = item.get("stats") if isinstance(item, dict) else None
    if not isinstance(raw, dict):
        return None
    allowed = {label for _table, label in RULE_TABLES}
    parts = []
    for part in raw.get("parts") or []:
        if not isinstance(part, dict):
            continue
        label = part.get("label")
        if label not in allowed:
            continue
        try:
            count = int(part.get("n") or 0)
        except (TypeError, ValueError):
            continue
        if count > 0:
            parts.append({"label": label, "n": count})
    try:
        standards = int(raw.get("standards") or 0)
    except (TypeError, ValueError):
        standards = 0
    if standards < 1 and not parts:
        return None
    return {"standards": max(0, standards), "parts": parts}


def present_catalog(state, folder=None):
    stored = state.get("catalog") or []
    if not stored:
        allowed = set(state.get("allowed") or [])
        stored = [
            {
                "id": item["id"],
                "name": item["name"],
                "corpora": list(item["corpora"]),
                "owned": item["id"] in allowed,
                "ready": True,
                "expires": state.get("expires") or "",
            }
            for item in LIBS
        ]
    synced = state.get("libraries") or {}
    rows = []
    for item in stored:
        lib = str(item.get("id") or "")
        if not lib or any(ch not in "abcdefghijklmnopqrstuvwxyz0123456789_-" for ch in lib):
            continue
        name = str(item.get("name") or lib)
        owned = bool(item.get("owned"))
        ready = bool(item.get("ready", True))
        if not ready:
            status = "preparing"
        elif owned:
            status = "owned"
        else:
            status = "for_sale"
        slot = synced.get(lib) or {}
        corpora = [str(corpus) for corpus in (item.get("corpora") or []) if isinstance(corpus, str)]
        updates = item.get("updates")
        if updates is None:
            updates = bool(owned)
        else:
            updates = bool(updates)
        purchase = ""
        if status == "for_sale":
            purchase = "请在购买时的下单页购买「%s」。型号有更新一年、更新三年、更新五年。本机页面不能付款。" % name
        elif status == "owned" and not updates:
            purchase = "「%s」的更新已到期。已经同步的数据还可以查询，之后的新版本不会再下来。要继续更新，请在购买时的下单页购买续费包。本机页面不能付款。" % name
        rows.append({
            "id": lib,
            "name": name,
            "corpora": corpora,
            "owned": owned,
            "ready": ready,
            "status": status,
            "updates": updates if owned else False,
            "queryable": lib in LIB_BY_ID and owned,
            "expires": item.get("expires") or "",
            "synced": bool(slot.get("ok")),
            "detail": slot.get("detail") or "",
            "at": slot.get("at") or "",
            "purchase": purchase,
            "stats": None,
            "official": stats_from_catalog(item),
            "published_on": item.get("published_on") if _date_text(item.get("published_on")) else "",
        })
        local_stats = library_stats(Path(folder) / FILES[lib]) if folder and lib in FILES else None
        rows[-1]["stats"] = local_stats or rows[-1]["official"]
    return rows


def catalog_by_corpus(state):
    found = {}
    for item in present_catalog(state):
        for corpus in item["corpora"]:
            found[corpus] = item
    return found


def ensure_api_key(folder):
    conn = connect(folder)
    try:
        row = conn.execute("SELECT token FROM api_keys WHERE revoked=0 ORDER BY id LIMIT 1").fetchone()
        if row:
            return row["token"]
        token = "LOCAL-" + secrets.token_hex(12)
        conn.execute(
            "INSERT INTO api_keys (name, token, created_at, revoked) VALUES ('默认', ?, ?, 0)",
            (token, now()),
        )
        conn.commit()
        return token
    finally:
        conn.close()


def check_api_key(folder, token):
    if not token:
        return None
    conn = connect(folder)
    try:
        row = conn.execute("SELECT * FROM api_keys WHERE token=? AND revoked=0", (token,)).fetchone()
        if row is None or not hmac.compare_digest(row["token"], token):
            return None
        conn.execute("UPDATE api_keys SET last_used_at=? WHERE id=?", (now(), row["id"]))
        conn.commit()
        return row
    finally:
        conn.close()


def log_call(folder, key_id, path, summary, code):
    conn = connect(folder)
    try:
        conn.execute(
            "INSERT INTO calls (key_id, at, path, summary, code) VALUES (?, ?, ?, ?, ?)",
            (key_id, now(), path, summary[:120], code),
        )
        last = conn.execute("SELECT id FROM calls ORDER BY id DESC LIMIT 1 OFFSET 1999").fetchone()
        if last:
            conn.execute("DELETE FROM calls WHERE id<=?", (last["id"],))
        conn.commit()
    finally:
        conn.close()


def list_keys(folder):
    conn = connect(folder)
    try:
        return conn.execute("SELECT * FROM api_keys ORDER BY id DESC").fetchall()
    finally:
        conn.close()


def _needle(query):
    return str(query or "").strip()[:80]


def _hit(query, *parts):
    needle = _needle(query).casefold()
    if not needle:
        return True
    return needle in " ".join(str(part or "") for part in parts).casefold()


def call_page(folder, key_id, page, summary="", path="", code=""):
    where = "key_id=?"
    args = [int(key_id)]
    needle = _needle(summary)
    if needle:
        where += " AND summary LIKE ?"
        args.append("%" + needle.replace("%", "").replace("_", "") + "%")
    if path in CALL_PATHS:
        where += " AND path=?"
        args.append(path)
    if code in CALL_CODES:
        where += " AND code=?"
        args.append(int(code))
    conn = connect(folder)
    try:
        total = conn.execute("SELECT COUNT(*) FROM calls WHERE " + where, args).fetchone()[0]
        page, pages = clamp_page(page, total)
        rows = conn.execute(
            "SELECT at, path, summary, code FROM calls WHERE " + where + " ORDER BY id DESC LIMIT ? OFFSET ?",
            args + [PAGE_SIZE, (page - 1) * PAGE_SIZE],
        ).fetchall()
        return rows, total, page, pages
    finally:
        conn.close()


def create_api_key(folder, name):
    token = "LOCAL-" + secrets.token_hex(12)
    conn = connect(folder)
    try:
        conn.execute(
            "INSERT INTO api_keys (name, token, created_at, revoked) VALUES (?, ?, ?, 0)",
            ((name or "未命名").strip()[:40], token, now()),
        )
        conn.commit()
    finally:
        conn.close()
    return token


def revoke_api_key(folder, key_id):
    conn = connect(folder)
    try:
        conn.execute("UPDATE api_keys SET revoked=1 WHERE id=?", (int(key_id),))
        conn.commit()
    finally:
        conn.close()


def secret(folder):
    path = folder / "web.secret"
    if not path.is_file():
        path.write_bytes(secrets.token_bytes(32))
    return path.read_bytes()


def make_token(folder, user):
    exp = str(int(time.time()) + 12 * 3600)
    payload = user + "." + exp
    sign = hmac.new(secret(folder), payload.encode(), hashlib.sha256).hexdigest()
    return payload + "." + sign


def read_token(folder, header):
    cookie = ""
    for part in (header or "").split(";"):
        part = part.strip()
        if part.startswith("std_local="):
            cookie = part.split("=", 1)[1]
    bits = cookie.split(".")
    if len(bits) != 3:
        return ""
    payload = bits[0] + "." + bits[1]
    sign = hmac.new(secret(folder), payload.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sign, bits[2]):
        return ""
    if int(bits[1]) < time.time():
        return ""
    return bits[0]


def password_ok(given, expected):
    if not expected:
        return False
    return hmac.compare_digest(
        hashlib.sha256(given.encode()).hexdigest(),
        hashlib.sha256(expected.encode()).hexdigest(),
    )


PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
:root {{
  --bg:#07131c; --panel:#102838; --line:#3d6478; --text:#f4f8fb; --muted:#d5e2ec;
  --accent:#5dffe4; --ink:#04241e; --gold:#ffc857; --gold-ink:#1c1400;
}}
body {{ margin:0; font:15px/1.6 "Segoe UI","Microsoft YaHei",sans-serif; color:var(--text);
  background:radial-gradient(1100px 420px at 8% -10%, rgba(93,255,228,.18), transparent 60%),
    radial-gradient(800px 360px at 100% 0%, rgba(90,150,255,.16), transparent 55%), var(--bg); }}
a {{ color:#8dfff0; }}
header {{ position:sticky; top:0; z-index:2; display:flex; gap:10px; align-items:center; padding:12px 20px;
  background:rgba(7,19,28,.94); border-bottom:1px solid var(--line); }}
header b {{ color:var(--accent); letter-spacing:.12em; font-size:14px; }}
header nav {{ display:flex; flex-wrap:wrap; gap:6px; }}
header a {{ color:var(--text); text-decoration:none; padding:6px 12px; border-radius:999px; }}
header a.on {{ background:var(--accent); color:var(--ink); font-weight:700; }}
header a.exit {{ margin-left:auto; border:1px solid var(--line); }}
main {{ max-width:1180px; margin:0 auto; padding:22px 20px 40px; }}
h1 {{ margin:0 0 8px; font-size:28px; letter-spacing:.04em; }}
h2 {{ margin:22px 0 10px; font-size:18px; color:var(--accent); }}
h3 {{ margin:8px 0 6px; font-size:18px; color:#fff; }}
.panel {{ background:var(--panel); border:1px solid var(--line); border-radius:16px; padding:14px 16px; margin:0 0 12px; }}
.table-wrap {{ overflow-x:auto; border:1px solid var(--line); border-radius:16px; background:var(--panel); }}
table {{ width:100%; border-collapse:collapse; }}
th, td {{ border-bottom:1px solid #245066; text-align:left; padding:10px 12px; vertical-align:top; color:var(--text); }}
th {{ background:#0c2230; color:var(--muted); font-size:13px; font-weight:650; }}
input, select, button {{ font:inherit; color:var(--text); background:#0b1e2b; border:1px solid #5d8498; border-radius:10px; padding:8px 12px; }}
button {{ background:var(--accent); color:var(--ink); border-color:transparent; font-weight:700; cursor:pointer; }}
.muted {{ color:var(--muted); }}
code {{ font-family:Consolas,monospace; color:#04241e; background:#bffaf0; padding:1px 6px; border-radius:6px; }}
form.login {{ max-width:380px; margin:12vh auto; background:var(--panel); padding:24px; border-radius:16px; border:1px solid var(--line); }}
form.login label {{ display:block; margin-top:10px; color:var(--muted); }}
form.login input {{ width:100%; box-sizing:border-box; margin-top:4px; }}
.note {{ background:#3d3118; color:#ffe7b8; border:1px solid #c4923a; border-radius:12px; padding:10px 12px; }}
.pager {{ display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin:12px 0; }}
.pager a, .pager b, .pager span.off {{ display:inline-block; min-width:32px; text-align:center; padding:6px 8px; border-radius:8px;
  background:#0c2230; border:1px solid var(--line); color:var(--text); text-decoration:none; }}
.pager b {{ background:var(--accent); color:var(--ink); border-color:transparent; }}
.pager span.off {{ color:#9fb3c2; }}
.pager form {{ display:inline-flex; gap:6px; margin:0; }}
.pager input {{ width:64px; }}
.examples {{ display:flex; flex-wrap:wrap; gap:8px; margin:8px 0 12px; }}
.examples a {{ background:#0c2230; border:1px solid var(--line); border-radius:999px; padding:6px 12px; text-decoration:none; color:var(--text); }}
.examples a.on {{ background:var(--accent); color:var(--ink); border-color:transparent; font-weight:700; }}
form.filters {{ display:flex; flex-wrap:wrap; gap:8px; align-items:center; }}
form.filters label {{ display:flex; align-items:center; gap:6px; color:var(--muted); }}
form.filters input {{ min-width:min(100%, 180px); }}
form.filters select {{ width:auto; }}
form.filters a {{ color:var(--text); }}
dialog.modal {{ position:fixed; top:50%; left:50%; transform:translate(-50%, -50%); margin:0; max-height:min(86vh, 820px); overflow:auto; border:1px solid var(--line); border-radius:16px; padding:18px; width:min(960px, 94vw); background:#102838; color:var(--text); z-index:30; }}
dialog.modal::backdrop {{ background:rgba(4,10,16,.72); }}
dialog.modal .modal-bar {{ display:flex; align-items:center; justify-content:space-between; gap:16px; margin:0 0 12px; }}
dialog.modal .modal-bar h2 {{ margin:0; font-size:18px; color:#fff; }}
dialog.modal a.close {{ text-decoration:none; border:1px solid var(--line); border-radius:8px; padding:6px 12px; background:#0c2230; color:var(--text); }}
.cards {{ display:grid; grid-template-columns:repeat(auto-fill, minmax(280px, 1fr)); gap:14px; margin:0 0 18px; }}
.card {{ position:relative; background:linear-gradient(180deg, #14344a, #102838); border:1px solid var(--line); border-radius:16px; padding:16px; }}
.card.owned {{ box-shadow:inset 0 0 0 1px rgba(93,255,228,.55); }}
.card.sale {{ border-color:#e0b15a; }}
.badge {{ display:inline-block; font-size:12px; padding:2px 8px; border-radius:999px; background:#bffaf0; color:#04241e; font-weight:700; }}
.badge.wait {{ background:#d5e2ec; color:#10202c; }}
.badge.stop {{ background:#ffc857; color:#1c1400; }}
.promo {{ display:inline-block; margin-left:8px; background:linear-gradient(90deg,#ff9f1a,#ffe08a); color:var(--gold-ink);
  font-weight:800; font-size:12px; letter-spacing:.08em; padding:2px 8px; border-radius:999px; vertical-align:middle; }}
.chips {{ margin:0; }}
.chips span {{ display:inline-block; margin:0 6px 6px 0; font-size:13px; color:#04241e; background:#9eefe4; border-radius:999px; padding:2px 8px; font-weight:650; }}
.stat {{ display:flex; flex-wrap:wrap; gap:16px; margin:12px 0 4px; }}
.stat div b {{ display:block; font-size:26px; line-height:1.15; color:#fff; font-variant-numeric:tabular-nums; }}
.stat div span {{ color:var(--muted); font-size:13px; }}
.card .links {{ margin:10px 0 0; }}
.card .links a {{ margin-right:14px; font-weight:700; }}
</style></head><body>{body}</body></html>"""


def page(title, body, here=""):
    links = [("home", "/home", "编目"), ("standards", "/standards", "标准原文"), ("search", "/search", "检索"), ("keys", "/keys", "接口秘钥")]
    nav = "".join(
        "<a href='%s'%s>%s</a>" % (href, " class='on'" if key == here else "", label)
        for key, href, label in links
    )
    shell = "<header><b>本地标准库</b><nav>%s</nav><a class='exit' href='/logout'>退出</a></header><main>%s</main>" % (nav, body)
    return PAGE.format(title=esc(title), body=shell)


def login_page(error=""):
    msg = "<p class='note'>%s</p>" % esc(error) if error else ""
    body = "<form class='login' method='post' action='/login'><h1>登录</h1>%s<label>账号</label><input name='user' style='width:100%%'><label>密码</label><input name='password' type='password' style='width:100%%'><p><button>进入</button></p></form>" % msg
    return PAGE.format(title="登录", body=body)


def code_status(folder):
    path = Path(folder) / "code.json"
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _date_text(value):
    text = str(value or "")
    if len(text) == 10 and text[4] == "-" and text[7] == "-" and text.replace("-", "").isdigit():
        return text
    return ""


def _fresh_listing(item):
    if item.get("status") != "for_sale":
        return False
    published = _date_text(item.get("published_on"))
    if not published:
        return False
    try:
        day = date.fromisoformat(published)
    except ValueError:
        return False
    age = (date.today() - day).days
    return 0 <= age <= 30


def _behind(item):
    if item.get("status") != "owned" or item.get("updates", True):
        return False
    official = (item.get("official") or {}).get("standards")
    local = (item.get("stats") or {}).get("standards")
    if official and local and int(official) != int(local):
        return True
    published = _date_text(item.get("published_on"))
    synced = _date_text((item.get("at") or "")[:10])
    return bool(published and synced and published > synced)


def _card(item):
    if item["status"] == "preparing":
        label, kind = "还不能购买", "wait"
    elif item["status"] == "owned" and not item.get("updates", True):
        label, kind = "更新已到期", "stop"
    elif item["status"] == "owned" and not item.get("queryable", True):
        label, kind = "这一版还不能查询", "stop"
    elif item["status"] == "owned":
        label, kind = "已开通", "owned"
    else:
        label, kind = "未购买", "wait"
    chips = "".join("<span>%s</span>" % esc(corpus) for corpus in item.get("corpora") or [])
    stats = item.get("stats") or {}
    numbers = ["<div><b>%d</b><span>标准</span></div>" % int(stats.get("standards") or 0)] if stats else []
    for part in stats.get("parts") or []:
        numbers.append("<div><b>%d</b><span>%s</span></div>" % (int(part["n"]), esc(part["label"])))
    stat_html = "<div class='stat'>%s</div>" % "".join(numbers) if numbers else "<p class='muted'>还没有条数。购买并同步后显示。</p>"
    meta = []
    if item["status"] == "owned":
        meta.append("订购更新至 %s" % esc(item.get("expires") or "—"))
        if item.get("at"):
            meta.append("本机同步于 %s" % esc(item["at"]))
    if item.get("published_on"):
        meta.append("官方数据更新至 %s" % esc(item["published_on"]))
    meta_html = "<p class='muted'>%s</p>" % " · ".join(meta) if meta else ""
    if _behind(item):
        local_n = int((item.get("stats") or {}).get("standards") or 0)
        official_n = int((item.get("official") or {}).get("standards") or 0)
        gap = ""
        if local_n and official_n and local_n != official_n:
            gap = "本机 %d 项标准，官方已到 %d 项。" % (local_n, official_n)
        meta_html += "<p class='note'>%s本机的标准清单和解析数据停在上次同步，已经落后于官方。</p>" % gap
    extra = ""
    if item["status"] == "owned":
        extra = "<p class='links'><a href='/standards?%s'>原文</a><a href='/search?%s'>检索</a></p>" % (
            urlencode([("lib", item["id"])]),
            urlencode([("corpus", (item.get("corpora") or [""])[0])]),
        )
    elif item["status"] == "preparing":
        extra = "<p class='muted'>还不能购买。</p>"
    promo = "<span class='promo'>新上架</span>" if _fresh_listing(item) else ""
    card_class = "card owned" if item["status"] == "owned" else ("card sale" if promo else "card")
    return (
        "<article class='%s'><span class='badge %s'>%s</span>%s<h3>%s</h3><p class='chips'>%s</p>%s%s%s</article>"
        % (card_class, kind if kind != "owned" else "", esc(label), promo, esc(item["name"]), chips, stat_html, meta_html, extra)
    )


def home_page(folder, state):
    program = code_status(folder)
    owned_cards = []
    other_cards = []
    for item in present_catalog(state, folder):
        card = _card(item)
        if item["status"] == "owned":
            owned_cards.append(card)
        else:
            other_cards.append(card)
    blocked = state.get("blocked") or ""
    banner = "<p class='note'>%s</p>" % esc(blocked) if blocked else ""
    errors = "".join("<p class='note'>%s</p>" % esc(text) for text in (state.get("key_errors") or []) if text)
    sections = (
        "<h2>已开通</h2><div class='cards'>%s</div>" % ("".join(owned_cards) or "<p class='muted'>还没有开通的库。</p>")
        + "<h2>未开通</h2><p class='muted'>%s</p><div class='cards'>%s</div>" % (
            esc(PURCHASE),
            "".join(other_cards) or "<p class='muted'>没有其他库。</p>",
        )
    )
    extras = []
    for token in load_extra_keys(folder):
        extras.append(
            "<li><code>%s</code> <form method='post' action='/home' style='display:inline'>"
            "<input type='hidden' name='action' value='remove'><input type='hidden' name='tail' value='%s'>"
            "<button>移除</button></form></li>" % (esc(mask_token(token)), esc(token[-4:]))
        )
    extra_html = "<ul>%s</ul>" % "".join(extras) if extras else "<p class='muted'>还没有加购秘钥。</p>"
    body = (
        "<h1>数据编目</h1>"
        "<p class='muted'>程序版本 %s，%s。已开通的会同步到这台机器。更新至那天之前还会下载新版本。到期之后，已开通库的标准清单和解析数据不再下载，已经同步的还可以查询。编目、新上架的库和官方数据更新日期仍会同步，用来对比本机是否落后。官方没有新发布，就不会有新数据。</p>"
        "<p class='note'>%s下单后把发货秘钥填在下面。</p>"
        % (
            esc(program.get("version") or "尚未检查"),
            esc(program.get("detail") or "还没有向平台核对过程序"),
            esc(PURCHASE),
        )
        + banner + errors
        + "<h2>加购秘钥</h2>"
        + "<form method='post' action='/home' class='panel'><input type='hidden' name='action' value='add'>"
        + "<input name='token' placeholder='订购秘钥' autocomplete='off'> <button>保存并同步</button></form>"
        + extra_html
        + sections
    )
    return page("编目", body, "home")


def _standards(folder, lib_id):
    path = folder / FILES[lib_id]
    if not path.is_file():
        return []
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(standards)")}
        wanted = [name for name in ("doc_no", "title", "effective_on", "source_url", "pdf_file", "status", "note") if name in columns]
        if "doc_no" not in wanted:
            return []
        return [dict(row) for row in conn.execute(
            "SELECT " + ", ".join(wanted) + " FROM standards ORDER BY effective_on DESC"
        )]
    finally:
        conn.close()


def pdf_names(folder, lib_id):
    names = []
    for row in _standards(folder, lib_id):
        name = safe_pdf_name(row.get("pdf_file") or "")
        if name and name not in names:
            names.append(name)
    return names


def clamp_page(page, total, size=PAGE_SIZE):
    try:
        page = int(page)
    except (TypeError, ValueError):
        page = 1
    pages = max(1, (int(total) + size - 1) // size) if int(total) else 1
    return min(max(page, 1), pages), pages


def _select(name, value, options):
    bits = ["<select name='%s'>" % esc(name)]
    for item, label in options:
        picked = " selected" if str(item) == str(value or "") else ""
        bits.append("<option value='%s'%s>%s</option>" % (esc(item), picked, esc(label)))
    bits.append("</select>")
    return "".join(bits)


def filter_form(action, fields, keep):
    hidden = "".join(
        "<input type='hidden' name='%s' value='%s'>" % (esc(key), esc(item))
        for key, item in keep
        if str(item) != ""
    )
    controls = []
    active = False
    for field in fields:
        if field["kind"] == "text":
            value = _needle(field.get("value"))
            active = active or bool(value)
            controls.append(
                "<label>%s<input name='%s' value='%s' placeholder='%s'></label>"
                % (esc(field["label"]), esc(field["name"]), esc(value), esc(field.get("placeholder") or ""))
            )
        else:
            value = field.get("value") or ""
            allowed = {item for item, _label in field["options"]}
            if value not in allowed:
                value = ""
            active = active or bool(value)
            controls.append("<label>%s%s</label>" % (esc(field["label"]), _select(field["name"], value, field["options"])))
    clear = ""
    if active:
        href = action + ("?" + urlencode([(key, item) for key, item in keep if str(item) != ""]) if keep else "")
        clear = "<a href='%s'>清除</a>" % esc(href or action)
    return (
        "<form method='get' action='%s' class='panel filters'>%s%s<button>筛选</button>%s</form>"
        % (esc(action), hidden, "".join(controls), clear)
    )


def pager(path, page_name, page, pages, total, keep):
    def href(number):
        pairs = [(key, value) for key, value in keep if key != page_name and str(value) != ""]
        pairs.append((page_name, str(number)))
        return path + "?" + urlencode(pairs)

    bits = ["<nav class='pager'>"]
    if page > 1:
        bits.append("<a href='%s'>首页</a><a href='%s'>上一页</a>" % (esc(href(1)), esc(href(page - 1))))
    else:
        bits.append("<span class='off'>首页</span><span class='off'>上一页</span>")
    shown = {1, pages}
    for number in range(page - 2, page + 3):
        if 1 <= number <= pages:
            shown.add(number)
    last = 0
    for number in range(1, pages + 1):
        if number not in shown:
            continue
        if last and number > last + 1:
            bits.append("<span class='off'>…</span>")
        if number == page:
            bits.append("<b>%d</b>" % number)
        else:
            bits.append("<a href='%s'>%d</a>" % (esc(href(number)), number))
        last = number
    if page < pages:
        bits.append("<a href='%s'>下一页</a><a href='%s'>末页</a>" % (esc(href(page + 1)), esc(href(pages))))
    else:
        bits.append("<span class='off'>下一页</span><span class='off'>末页</span>")
    hidden = "".join(
        "<input type='hidden' name='%s' value='%s'>" % (esc(key), esc(value))
        for key, value in keep
        if key != page_name and str(value) != ""
    )
    bits.append(
        "<form method='get' action='%s'>%s<input name='%s' value='%d' inputmode='numeric' aria-label='页码'><button>跳转</button></form>"
        % (esc(path), hidden, esc(page_name), page)
    )
    bits.append("<span class='muted'>共 %d 条，第 %d / %d 页</span></nav>" % (total, page, pages))
    return "".join(bits)


def standards_page(folder, state, picked, page_no="1", notice="", query="", progress=""):
    allowed = [lib for lib in (state.get("allowed") or []) if lib in LIB_BY_ID]
    if state.get("blocked"):
        return page("标准原文", "<p class='note'>%s</p>" % esc(state["blocked"]), "standards")
    if not allowed:
        return page("标准原文", "<p>还没有订购的库。</p>", "standards")
    lib_id = picked if picked in allowed else allowed[0]
    item = LIB_BY_ID[lib_id]
    query = _needle(query)
    progress = progress if progress in STATUS else ""
    rows = [
        row for row in _standards(folder, lib_id)
        if (not progress or row.get("status") == progress) and _hit(query, row.get("doc_no"), row.get("title"))
    ]
    current, pages = clamp_page(page_no, len(rows))
    start = (current - 1) * PAGE_SIZE
    shown = rows[start:start + PAGE_SIZE]
    switches = "".join(
        "<a href='/standards?%s'%s>%s</a>" % (
            urlencode([("lib", one), ("q", query), ("progress", progress)]),
            " class='on'" if one == lib_id else "",
            esc(LIB_BY_ID[one]["name"]),
        )
        for one in allowed
    )
    notes = ["<p class='note'>购买的是接口和已经解析、会继续更新的数据。原文 PDF 只是方便对照，不是单独出售的文件。</p>"]
    if notice == "pick":
        notes.append("<p class='note'>先勾选要打包的原文，或点「打包全部」。</p>")
    current_info = None
    for entry in present_catalog(state, folder):
        if entry["id"] == lib_id:
            current_info = entry
            break
    if current_info and _behind(current_info):
        notes.append("<p class='note'>这里的清单是本机上次同步的版本。官方数据更新至 %s。</p>" % esc(current_info.get("published_on") or ""))
    body = []
    for offset, row in enumerate(shown):
        source = row.get("source_url") or ""
        source_html = "<span class='muted'>未记录</span>" if not source else "<a href='%s' target='_blank' rel='noopener'>来源网站</a>" % esc(source)
        pdf_name = safe_pdf_name(row.get("pdf_file") or "")
        if pdf_name:
            pick = "<input type='checkbox' name='pdf' value='%s' data-lib='%s'> " % (esc(pdf_name), esc(lib_id))
            pdf_html = "<a href='/pdf/%s/%s'>下载原文</a>" % (lib_id, esc(pdf_name))
        else:
            pick = ""
            pdf_html = "<span class='muted'>没有原文</span>"
        body.append("<tr><td>%s%d</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            pick, start + offset + 1,
            esc(row.get("doc_no")), esc(row.get("title")), esc(row.get("effective_on")),
            esc(STATUS.get(row.get("status") or "", row.get("status") or "")), source_html, pdf_html,
        ))
    filters = filter_form("/standards", [
        {"kind": "text", "name": "q", "value": query, "label": "编号或名称", "placeholder": "例如 GB 18918"},
        {"kind": "select", "name": "progress", "value": progress, "label": "进度", "options": [("", "全部进度")] + [(key, label) for key, label in STATUS.items()]},
    ], [("lib", lib_id)])
    if not _standards(folder, lib_id):
        table = "<p class='muted'>这份库还没有同步下来。</p>"
    elif not rows:
        table = filters + "<p class='muted'>没有符合的标准。</p>"
    else:
        table = (
            filters
            + "<form method='post' action='/standards'>"
            + "<input type='hidden' name='lib' value='%s'><input type='hidden' name='page' value='%d'><input type='hidden' name='q' value='%s'><input type='hidden' name='progress' value='%s'>"
            + "<p><button name='action' value='pack'>打包所选</button> "
            + "<button name='action' value='pack-all'>打包全部</button> "
            + "<span class='muted'>勾选本页的若干份，或直接打包这一库的全部原文。</span></p>"
            + "<div class='table-wrap'><table><tr><th><input type='checkbox' aria-label='全选本页' onclick=\"var box=this;var nodes=document.querySelectorAll('input[data-lib=&quot;%s&quot;]');for(var i=0;i<nodes.length;i++)nodes[i].checked=box.checked;\"> 序号</th>"
            + "<th>编号</th><th>名称</th><th>实施</th><th>进度</th><th>来源</th><th>原文</th></tr>%s</table></div></form>%s"
        ) % (
            esc(lib_id),
            current,
            esc(query),
            esc(progress),
            esc(lib_id),
            "".join(body),
            pager("/standards", "page", current, pages, len(rows), [("lib", lib_id), ("q", query), ("progress", progress)]),
        )
    if len(allowed) > 1:
        head = "<p class='examples'>" + switches + "</p>"
    else:
        head = "<h2>%s</h2>" % esc(item["name"])
    return page("标准原文", "".join(notes) + head + table, "standards")


def search_page(folder, state, args):
    allowed = set(state.get("allowed") or [])
    corpora = [corpus for lib in LIBS if lib["id"] in allowed for corpus in lib["corpora"]]
    options = "".join("<option%s>%s</option>" % (" selected" if corpus == args.get("corpus") else "", esc(corpus)) for corpus in corpora)
    form = (
        "<form method='get' action='/search' class='panel examples'>"
        "<select name='corpus'>%s</select> "
        "<input name='item' value='%s' placeholder='项目、条文号或污染物'> "
        "<input name='doc' value='%s' placeholder='标准号，可空'> "
        "<button>检索</button></form>"
    ) % (options, esc(args.get("item")), esc(args.get("doc")))
    if state.get("blocked"):
        return page("检索", form + "<p class='note'>%s</p>" % esc(state["blocked"]), "search")
    item = (args.get("item") or "").strip()
    examples = "".join(
        "<a href='/search?%s'>%s · %s</a>" % (urlencode([("corpus", corpus), ("item", sample)]), esc(corpus), esc(sample))
        for corpus, sample in EXAMPLES if corpus in corpora
    )
    hint = "<p class='muted'>项目留空不能检索。点一个示例，看已经拆出的数据。</p><p class='examples'>%s</p>" % examples
    if not item:
        return page("检索", form + hint, "search")
    corpus = args.get("corpus") or (corpora[0] if corpora else "")
    lib = CORPUS_LIB.get(corpus, "")
    if lib not in allowed:
        return page("检索", form + "<p class='note'>这把订购秘钥没有这个库。</p>", "search")
    conns = open_libs(folder, allowed)
    try:
        payload, code = std_api.lookup(conns.get("water"), conns.get("food"), {
            "corpus": corpus,
            "item": item,
            "doc": args.get("doc") or "",
            "on": "",
            "region": "",
            "column_label": "",
            "monitor_at": "",
            "unit": "",
            "food": "",
            "subject": "",
        }, conns.get("cosmetic"), conns.get("eee"), conns.get("fire"))
    finally:
        close_libs(conns)
    if code != 200:
        return page("检索", form + "<p class='note'>%s</p>" % esc(payload.get("error") or "没有查到"), "search")
    rows = payload.get("rows") or []
    if not rows:
        note = payload.get("note") or "没有对上的条款。没有对上，不要理解成没有这条要求。"
        return page("检索", form + hint + "<p class='note'>%s</p>" % esc(note), "search")
    used = []
    seen = set()
    for key, label in SHOW:
        if any(row.get(key) not in (None, "") for row in rows) and label not in seen:
            used.append((key, label))
            seen.add(label)
    current, pages = clamp_page(args.get("page"), len(rows))
    start = (current - 1) * PAGE_SIZE
    head = "<th>序号</th>" + "".join("<th>%s</th>" % esc(label) for _key, label in used)
    body = []
    for offset, row in enumerate(rows[start:start + PAGE_SIZE]):
        cells = "".join("<td>%s</td>" % esc(row.get(key) if row.get(key) is not None else "") for key, _label in used)
        body.append("<tr><td>%d</td>%s</tr>" % (start + offset + 1, cells))
    cap = "<p class='muted'>一次最多列出 300 条。</p>" if len(rows) >= 300 else ""
    nav = pager("/search", "page", current, pages, len(rows), [
        ("corpus", corpus), ("item", item), ("doc", args.get("doc") or ""),
    ])
    return page("检索", form + cap + "<div class='table-wrap'><table><tr>" + head + "</tr>" + "".join(body) + "</table></div>" + nav, "search")


def keys_page(folder, fresh="", page_no="1", key_id="", call_no="1", query="", state="", call_query="", call_path="", call_code=""):
    query = _needle(query)
    state = state if state in ("active", "revoked") else ""
    call_query = _needle(call_query)
    call_path = call_path if call_path in CALL_PATHS else ""
    call_code = call_code if call_code in CALL_CODES else ""
    all_rows = list(list_keys(folder))
    listed = []
    for row in all_rows:
        if state == "active" and row["revoked"]:
            continue
        if state == "revoked" and not row["revoked"]:
            continue
        if _hit(query, row["name"], row["token"]):
            listed.append(row)
    current, pages = clamp_page(page_no, len(listed))
    start = (current - 1) * PAGE_SIZE
    rows = []
    opened = None
    for row in listed[start:start + PAGE_SIZE]:
        state_label = "已停用" if row["revoked"] else "可用"
        rows.append(
            "<tr><td>%s</td><td><a href='/keys?%s'><code>%s</code></a></td><td>%s</td><td>%s</td><td>%s</td><td><form method='post' action='/keys'>"
            "<input type='hidden' name='action' value='revoke'><input type='hidden' name='id' value='%s'>"
            "<input type='hidden' name='page' value='%d'><input type='hidden' name='q' value='%s'><input type='hidden' name='state' value='%s'><button>停用</button></form></td></tr>" % (
                esc(row["name"]),
                urlencode([("page", current), ("q", query), ("state", state), ("id", row["id"]), ("call_page", 1)]),
                esc(row["token"]),
                esc(row["created_at"]),
                esc(row["last_used_at"] or ""),
                state_label,
                row["id"],
                current,
                esc(query),
                esc(state),
            )
        )
        if str(row["id"]) == str(key_id):
            opened = row
    if opened is None and key_id.isdigit():
        for row in all_rows:
            if str(row["id"]) == str(key_id):
                opened = row
                break
    dialog = ""
    if opened is not None:
        calls, total, call_current, call_pages = call_page(folder, opened["id"], call_no, call_query, call_path, call_code)
        if calls:
            call_rows = "".join(
                "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
                    esc(row["at"]), esc(row["path"]), esc(row["summary"]), esc(row["code"]),
                )
                for row in calls
            )
            call_table = "<div class='table-wrap'><table><tr><th>时间</th><th>路径</th><th>内容</th><th>结果</th></tr>%s</table></div>" % call_rows
        elif call_query or call_path or call_code:
            call_table = "<p class='muted'>没有符合的调用。</p>"
        else:
            call_table = "<p class='muted'>还没有调用。</p>"
        call_nav = pager(
            "/keys", "call_page", call_current, call_pages, total,
            [("page", current), ("q", query), ("state", state), ("id", opened["id"]), ("call_q", call_query), ("call_path", call_path), ("call_code", call_code)],
        ) if total else ""
        close_href = "/keys?" + urlencode([("page", current), ("q", query), ("state", state)])
        dialog = (
            "<dialog class='modal' id='calls' data-close='%s'><header class='modal-bar'><h2>%s 的调用记录</h2>"
            "<a class='close' href='%s'>关闭</a></header>%s%s%s</dialog>"
            "<script>var box=document.getElementById('calls');box.showModal();"
            "box.addEventListener('cancel',function(event){event.preventDefault();location.href=box.getAttribute('data-close');});</script>"
        ) % (
            esc(close_href),
            esc(opened["name"]),
            esc(close_href),
            filter_form("/keys", [
                {"kind": "text", "name": "call_q", "value": call_query, "label": "内容", "placeholder": "例如氨氮"},
                {"kind": "select", "name": "call_path", "value": call_path, "label": "路径", "options": [("", "全部路径")] + [(item, item) for item in CALL_PATHS]},
                {"kind": "select", "name": "call_code", "value": call_code, "label": "结果", "options": [("", "全部结果")] + [(item, item) for item in CALL_CODES]},
            ], [("page", current), ("q", query), ("state", state), ("id", opened["id"])]),
            call_table,
            call_nav,
        )
    fresh_html = "<p class='note'>新秘钥：<code>%s</code></p>" % esc(fresh) if fresh else ""
    if not all_rows:
        listing = "<p class='muted'>还没有接口秘钥。</p>"
    else:
        listing = filter_form("/keys", [
            {"kind": "text", "name": "q", "value": query, "label": "名称或秘钥", "placeholder": "例如车间"},
            {"kind": "select", "name": "state", "value": state, "label": "状态", "options": [("", "全部状态"), ("active", "可用"), ("revoked", "已停用")]},
        ], [])
        if rows:
            listing += "<div class='table-wrap'><table><tr><th>名称</th><th>秘钥</th><th>创建</th><th>最近调用</th><th>状态</th><th></th></tr>" + "".join(rows) + "</table></div>"
            listing += pager("/keys", "page", current, pages, len(listed), [("q", query), ("state", state)])
        else:
            listing += "<p class='muted'>没有符合的秘钥。</p>"
    body = (
        "<h1>接口秘钥</h1>"
        "<p class='muted'>别的程序调用本机接口时，在请求头带上 <code>X-Api-Key</code>。这和向平台同步用的订购秘钥不是同一把。点秘钥查看这一把的调用记录。</p>"
        + fresh_html
        + "<form method='post' action='/keys' class='panel'><input type='hidden' name='action' value='create'>"
        "<input name='name' placeholder='名称，例如车间服务'><button>生成</button></form>"
        + listing
        + dialog
    )
    return page("接口秘钥", body, "keys")


def open_libs(folder, allowed):
    conns = {}
    for lib in allowed:
        filename = FILES.get(lib)
        if not filename:
            continue
        path = folder / filename
        if not path.is_file():
            continue
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        conns[lib] = conn
    return conns


def close_libs(conns):
    for conn in conns.values():
        conn.close()


def cache_pdf(cfg, lib_id, name):
    name = safe_pdf_name(name)
    if not name or lib_id not in LIB_BY_ID:
        return None, "没有这个原文"
    dest = cfg["data_dir"] / "pdf" / lib_id / name
    if dest.is_file() and dest.stat().st_size > 0:
        return dest, ""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".part")
    req = urllib.request.Request(
        cfg["upstream"] + "/api/sync/pdf/" + lib_id + "/" + name,
        headers={"X-Std-Key": cfg["key"], "User-Agent": "std-node/1"},
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as resp, tmp.open("wb") as handle:
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                handle.write(chunk)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        if tmp.exists():
            tmp.unlink()
        return None, str(exc)
    os.replace(tmp, dest)
    return dest, ""


def build_zip(cfg, lib_id, only=None):
    names = pdf_names(cfg["data_dir"], lib_id)
    if only is not None:
        allowed = set(names)
        names = [name for name in only if name in allowed]
    buffer = io.BytesIO()
    missing = []
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        for name in names:
            path, error = cache_pdf(cfg, lib_id, name)
            if path is None:
                missing.append(name + " " + error)
                continue
            archive.write(path, name)
        if missing:
            archive.writestr("未能获取.txt", "\n".join(missing))
    return buffer.getvalue()
