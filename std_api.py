# -*- coding: utf-8 -*-
"""给智能体用的查询、文件效力和版本。不改库存的污染物名称。"""

import hashlib
import re
from datetime import date, datetime

import apply_rule

SCHEMA_VERSION = "1"
ROW_CAP = 300
FOOD_SOURCE = "https://sppt.cfsa.net.cn:8086/db"
EMISSION_SCOPES = ("国家水", "国家大气", "地方排放", "噪声", "固废")
QUALITY_SCOPES = ("环境空气质量", "地表水质量", "地下水质量", "海水水质", "声环境质量", "土壤质量")
CORPUS_SCOPES = {"排放": EMISSION_SCOPES, "环境质量": QUALITY_SCOPES}
NATURE_ORDER = (
    "强制性国家标准",
    "推荐性国家标准",
    "指导性技术文件",
    "食品安全国家标准",
    "地方标准",
    "推荐性地方标准",
    "生态环境标准",
    "化妆品技术规范",
)


def std_nature(doc_no, food=False):
    if "化妆品安全技术规范" in (doc_no or ""):
        return "化妆品技术规范"
    text = re.sub(r"\s+", "", doc_no or "").upper()
    if food:
        return "食品安全国家标准"
    if text.startswith("GB/Z"):
        return "指导性技术文件"
    if text.startswith("GB/T"):
        return "推荐性国家标准"
    if text.startswith("GB"):
        return "强制性国家标准"
    if text.startswith("DB") and re.match(r"DB\d+/T", text):
        return "推荐性地方标准"
    if text.startswith("DB"):
        return "地方标准"
    if text.startswith("HJ"):
        return "生态环境标准"
    return ""

DOC_RE = re.compile(
    r"(GB/T|GB/Z|HJ|DB\s*\d{2}|GB)\s*(?:/\s*)?(\d+(?:\.\d+)*)\s*[-—―–－]\s*(\d{4})",
    re.I,
)


def data_version(*paths):
    stamps = []
    for path in paths:
        if path.is_file():
            stat = path.stat()
            stamps.append((getattr(stat, "st_mtime_ns", int(stat.st_mtime * 1e9)), stat.st_size))
    if not stamps:
        return "0.0"
    day = datetime.fromtimestamp(max(item[0] for item in stamps) / 1e9).strftime("%Y-%m-%d")
    digest = hashlib.sha256(repr(stamps).encode()).hexdigest()[:8]
    return "%s.%s" % (day, digest)


def manifest(*paths):
    latest = 0
    for path in paths:
        if path.is_file():
            latest = max(latest, path.stat().st_mtime)
    built = datetime.fromtimestamp(latest).strftime("%Y-%m-%dT%H:%M:%S") if latest else ""
    return {
        "schema_version": SCHEMA_VERSION,
        "data_version": data_version(*paths),
        "built_at": built,
    }


def norm_key(doc_no):
    text = re.sub(r"\s+", "", doc_no or "")
    for dash in ("—", "―", "–", "－"):
        text = text.replace(dash, "-")
    return text.upper()


def canon_doc(prefix, number, year):
    prefix = re.sub(r"\s+", "", prefix).upper()
    if prefix.startswith("DB"):
        return "DB%s/%s-%s" % (prefix[2:], number, year)
    return "%s %s-%s" % (prefix, number, year)


def find_docs(text):
    found = []
    for match in DOC_RE.finditer(text or ""):
        found.append(canon_doc(match.group(1), match.group(2), match.group(3)))
    return found


def is_abolished(note):
    text = note or ""
    return any(token in text for token in ("标明废止", "公告废止", "集中复审废止", "记废止", "废止的地方标准", "不下载废止文本"))


def _prefer_successor(current, new_doc, by_key):
    if not current:
        return new_doc
    old = by_key.get(norm_key(current))
    new = by_key.get(norm_key(new_doc))
    if old and new:
        if (new.get("effective_on") or "") >= (old.get("effective_on") or ""):
            return new["doc_no"]
        return old["doc_no"]
    return new_doc


def replacement_index(standards):
    by_key = {norm_key(row["doc_no"]): row for row in standards}
    successor_of = {}
    replaces = {row["doc_no"]: [] for row in standards}
    abolished = set()
    for row in standards:
        note = row.get("note") or ""
        if is_abolished(note):
            abolished.add(row["doc_no"])
        for sentence in re.split(r"[。；;]", note):
            if re.search(r"没有[^。；;]{0,16}代替", sentence):
                continue
            body = sentence
            for token in ("部分代替", "部分被"):
                if token in body:
                    body = body.split(token, 1)[0]
            if "代替" not in body:
                continue
            before, after = body.split("代替", 1)
            own = norm_key(row["doc_no"])
            predecessors = [item for item in find_docs(after) if norm_key(item) != own]
            if predecessors:
                for pred in predecessors:
                    successor_of[norm_key(pred)] = _prefer_successor(
                        successor_of.get(norm_key(pred)), row["doc_no"], by_key
                    )
                    if pred not in replaces[row["doc_no"]]:
                        replaces[row["doc_no"]].append(pred)
                continue
            if "这一版" in after or "本标准" in after or find_docs(after):
                priors = [item for item in find_docs(before) if norm_key(item) != own]
                if priors:
                    successor_of[norm_key(row["doc_no"])] = _prefer_successor(
                        successor_of.get(norm_key(row["doc_no"])), priors[-1], by_key
                    )
    return by_key, successor_of, replaces, abolished


def published_on(row):
    stored = (row.get("published_on") or "").strip()
    if stored:
        return stored
    note = row.get("note") or ""
    own = norm_key(row.get("doc_no") or "")
    found = ""
    for sentence in re.split(r"[。；;]", note):
        for match in re.finditer(r"(\d{4}-\d{2}-\d{2})发布", sentence):
            window = sentence[max(0, match.start() - 24):match.end() + 24]
            docs = find_docs(window)
            if not docs or norm_key(docs[-1]) == own:
                found = match.group(1)
    return found


def corpus_of(scope, food=False):
    if food:
        return "食品"
    if scope == "化妆品":
        return "化妆品"
    if scope == "电子电器":
        return "电子电器"
    if scope == "消防":
        return "消防"
    if scope in QUALITY_SCOPES:
        return "环境质量"
    if scope in EMISSION_SCOPES:
        return "排放"
    return ""


def validity_of(row, on, by_key, successor_of, abolished):
    if row["doc_no"] in abolished:
        return "废止"
    successor = successor_of.get(norm_key(row["doc_no"]))
    if successor:
        other = by_key.get(norm_key(successor))
        if other is None or (other.get("effective_on") or "") <= on:
            return "被代替"
    if (row.get("effective_on") or "") > on:
        return "未生效"
    return "现行"


def stored_doc(token, by_key):
    row = by_key.get(norm_key(token))
    if row:
        return row["doc_no"]
    return token


def document_view(row, on, by_key, successor_of, replaces, abolished, food=False):
    successor = successor_of.get(norm_key(row["doc_no"]), "")
    source = (row.get("source_url") or "").strip()
    if food and not source:
        source = FOOD_SOURCE
    return {
        "doc_no": row["doc_no"],
        "title": row.get("title") or "",
        "corpus": corpus_of(row.get("scope") or "", food),
        "region": row.get("region") or ("全国" if food else ""),
        "published_on": published_on(row),
        "effective_on": row.get("effective_on") or "",
        "validity": validity_of(row, on, by_key, successor_of, abolished),
        "replaced_by": stored_doc(successor, by_key) if successor else "",
        "replaces": [stored_doc(item, by_key) for item in replaces.get(row["doc_no"], [])],
        "source_url": source,
        "status": row.get("status") or "",
        "nature": std_nature(row["doc_no"], food),
    }


def parse_on(raw):
    text = (raw or "").strip()
    if not text:
        return date.today().isoformat(), ""
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        return "", "日期要写成 YYYY-MM-DD"
    return text, ""


def match_documents(rows, doc, by_key):
    key = norm_key(doc)
    exact = [row for row in rows if norm_key(row["doc_no"]) == key]
    if exact:
        return exact
    like = [row for row in rows if key and key in norm_key(row["doc_no"])]
    return like


def _names(conn, item, corpus):
    if corpus in ("食品", "化妆品", "电子电器"):
        return [item], item
    resolved, _error = apply_rule.resolve_pollutant(conn, item)
    if resolved:
        return apply_rule.lookup_names(resolved), resolved
    if any(item in group for group in apply_rule.EQUIVALENT_NAMES):
        return apply_rule.lookup_names(item), item
    return [item], item


def _locator(page_no, column_label):
    label = column_label or ""
    table = ""
    if label.startswith("表") or label.startswith("附录"):
        table = label.split(" · ")[0]
    return {"page": page_no, "table": table}


def _vary(rows, key, getter):
    values = []
    seen = set()
    for row in rows:
        value = getter(row) or ""
        if value and value not in seen:
            seen.add(value)
            values.append(value)
    if len(values) > 1:
        return [key]
    return []


def _fire_has_clauses(conn):
    if conn is None:
        return False
    names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return "clauses" in names


def _lookup_fire(conn, item, on, doc):
    base = {
        "corpus": "消防",
        "item": item,
        "on": on,
        "not_in_corpus": conn is None,
        "missing": [],
        "count": 0,
        "truncated": False,
        "rows": [],
        "note": "GB 55037-2022、GB 55036-2022、GB/T 50966-2024 和 GB/T 51048-2025 的消防相关页已按页图拆出能对上原文措辞的条款。没有对上，不要理解成没有防火要求。这两本推荐性标准与 GB 55037-2022 不一致的，以 GB 55037-2022 为准。",
    }
    if not _fire_has_clauses(conn):
        base["missing"] = ["尚未拆条"] if conn is not None else []
        base["note"] = "住建部原文已下载。附件是逐页图片，条文还没有拆成数字。不要把查无此条理解成没有防火要求。"
        return base
    found = conn.execute(
        """SELECT s.doc_no, s.title, s.effective_on, c.article, c.item, c.condition,
                  c.operator, c.value_num, c.value_max, c.value_text, c.unit, c.page_no
           FROM clauses c JOIN standards s ON s.id=c.standard_id
           WHERE c.article=? OR c.item LIKE ? OR c.condition LIKE ? OR c.value_text LIKE ?
           ORDER BY s.doc_no, c.page_no, c.id""",
        (item, "%" + item + "%", "%" + item + "%", "%" + item + "%"),
    ).fetchall()
    rows = []
    for row in found:
        current = (row["effective_on"] or "") <= on
        if doc and norm_key(doc) not in norm_key(row["doc_no"]) and norm_key(row["doc_no"]) not in norm_key(doc):
            continue
        if not doc and not current:
            continue
        rows.append({
            "doc_no": row["doc_no"],
            "title": row["title"],
            "effective_on": row["effective_on"],
            "validity": "现行" if current else "未生效",
            "article": row["article"] or "",
            "item": row["item"] or "",
            "subject": row["condition"] or "",
            "conditions": {"article": row["article"] or "", "condition": row["condition"] or ""},
            "operator": row["operator"] or "",
            "value_num": row["value_num"],
            "value_max": row["value_max"],
            "value_text": row["value_text"] or "",
            "unit": row["unit"] or "",
            "page_no": row["page_no"],
            "locator": _locator(row["page_no"], row["article"] or ""),
        })
    if not rows:
        base["missing"] = ["未找到条款"]
        return base
    base.update({
        "not_in_corpus": False,
        "count": len(rows),
        "truncated": len(rows) > ROW_CAP,
        "rows": rows[:ROW_CAP],
    })
    return base


def lookup(conn, food_conn, args, cosmetic_conn=None, eee_conn=None, fire_conn=None):
    corpus = (args.get("corpus") or "").strip()
    item = (args.get("item") or "").strip()
    on, error = parse_on(args.get("on") or "")
    if corpus not in ("排放", "环境质量", "食品", "化妆品", "电子电器", "消防"):
        return {"error": "corpus 只能是排放、环境质量、食品、化妆品、电子电器或消防", "missing": ["corpus"]}, 400
    if not item:
        return {"error": "要填写项目", "missing": ["item"]}, 400
    if error:
        return {"error": error, "missing": ["on"]}, 400
    if corpus == "消防":
        return _lookup_fire(fire_conn, item, on, (args.get("doc") or "").strip()), 200
    if corpus == "电子电器":
        return _lookup_eee(eee_conn, item, on, (args.get("doc") or "").strip()), 200
    if corpus == "化妆品":
        return _lookup_cosmetic(cosmetic_conn, item, on), 200
    if corpus == "食品":
        return _lookup_food(food_conn, item, args, on), 200
    return _lookup_water(conn, corpus, item, args, on), 200


def _lookup_cosmetic(conn, item, on):
    base = {
        "corpus": "化妆品",
        "item": item,
        "on": on,
        "not_in_corpus": True,
        "missing": [],
        "count": 0,
        "truncated": False,
        "rows": [],
    }
    if conn is None:
        return base
    found = conn.execute(
        """SELECT s.doc_no, s.title, s.effective_on, s.note, s.pdf_file, s.status,
                  i.list_name, i.serial, i.name_zh, i.name_en, i.inci, i.scope, i.max_text,
                  i.other_limit, i.label_text, i.value_num, i.unit, i.page_no,
                  i.effective_on row_on, i.superseded_on, i.source_doc
           FROM ingredients i JOIN standards s ON s.id=i.standard_id
           WHERE i.name_zh=? OR i.name_en=? OR (i.inci!='' AND i.inci=?)""",
        (item, item, item),
    ).fetchall()
    rows = []
    for row in found:
        if (row["row_on"] or "") > on:
            continue
        if (row["superseded_on"] or "") and row["superseded_on"] <= on:
            continue
        number = row["value_num"]
        banned = row["list_name"].startswith("禁用")
        text = "禁用" if banned else (row["max_text"] or "")
        rows.append({
            "doc_no": row["doc_no"],
            "title": row["title"],
            "effective_on": row["effective_on"],
            "validity": "现行",
            "item": row["name_zh"],
            "subject": row["list_name"],
            "conditions": {
                "list_name": row["list_name"],
                "serial": row["serial"],
                "name_en": row["name_en"] or "",
                "inci": row["inci"] or "",
                "scope": row["scope"] or "",
                "other_limit": row["other_limit"] or "",
                "label": row["label_text"] or "",
                "source_doc": row["source_doc"] or "",
            },
            "operator": "le" if number is not None else "",
            "value_num": number,
            "value_text": text,
            "unit": row["unit"] or "",
            "page_no": row["page_no"],
            "locator": _locator(row["page_no"], row["list_name"]),
        })
    rows.sort(key=lambda item: (item["subject"], item["conditions"]["serial"] or 0))
    shown = rows[:ROW_CAP]
    base.update({
        "not_in_corpus": len(rows) == 0,
        "count": len(rows),
        "truncated": len(rows) > ROW_CAP,
        "rows": shown,
    })
    return base


def _lookup_eee(conn, item, on, doc):
    base = {
        "corpus": "电子电器",
        "item": item,
        "on": on,
        "not_in_corpus": True,
        "missing": [],
        "count": 0,
        "truncated": False,
        "rows": [],
    }
    if conn is None:
        return base
    found = conn.execute(
        """SELECT s.doc_no, s.title, s.effective_on, s.note, i.serial, i.name_zh, i.name_en,
                  i.abbr, i.cas, i.value_num, i.unit, i.page_no
           FROM substances i JOIN standards s ON s.id=i.standard_id
           WHERE i.name_zh=? OR i.abbr=? OR (i.cas!='' AND i.cas=?) OR i.name_en=?""",
        (item, item, item, item),
    ).fetchall()
    rows = []
    future = []
    for row in found:
        current = (row["effective_on"] or "") <= on
        if doc and norm_key(doc) not in norm_key(row["doc_no"]) and norm_key(row["doc_no"]) not in norm_key(doc):
            continue
        if not doc and not current:
            future.append(row["doc_no"])
            continue
        number = row["value_num"]
        rows.append({
            "doc_no": row["doc_no"],
            "title": row["title"],
            "effective_on": row["effective_on"],
            "validity": "现行" if current else "未生效",
            "item": row["name_zh"],
            "subject": "各均质材料",
            "conditions": {
                "abbr": row["abbr"] or "",
                "cas": row["cas"] or "",
                "name_en": row["name_en"] or "",
                "serial": row["serial"],
                "matrix": "各均质材料",
            },
            "operator": "le" if number is not None else "",
            "value_num": number,
            "value_text": "",
            "unit": row["unit"] or "",
            "page_no": row["page_no"],
            "locator": _locator(row["page_no"], "表A.1"),
        })
    if not rows and future:
        base["missing"] = ["尚未实施"]
        base["note"] = (
            "%s 尚未到实施日。指定 doc 可以查看表A.1。"
            "2026-01-01至2027-07-31，合格评定还可依据 GB/T 26572-2011 及其第1号修改单，那一份没有录入。"
        ) % "、".join(dict.fromkeys(future))
    base.update({
        "not_in_corpus": len(rows) == 0,
        "count": len(rows),
        "truncated": False,
        "rows": rows,
    })
    return base


def _lookup_water(conn, corpus, item, args, on):
    names, resolved = _names(conn, item, corpus)
    scopes = CORPUS_SCOPES[corpus]
    standards = [dict(row) for row in conn.execute("SELECT * FROM standards")]
    by_key, successor_of, replaces, abolished = replacement_index(standards)
    scope_marks = ",".join("?" * len(scopes))
    name_marks = ",".join("?" * len(names))
    sql = (
        """SELECT s.doc_no, s.title, s.effective_on, s.scope, s.region, s.note, s.source_url, s.status,
                  l.pollutant, l.column_label, l.monitor_at, l.operator, l.value_num, l.value_max,
                  l.value_text, l.unit, l.page_no
           FROM limits l JOIN standards s ON s.id=l.standard_id
           WHERE l.pollutant IN (%s) AND ifnull(s.scope,'') IN (%s)"""
        % (name_marks, scope_marks)
    )
    found = conn.execute(sql, list(names) + list(scopes)).fetchall()
    base = {
        "corpus": corpus,
        "item": resolved,
        "on": on,
        "not_in_corpus": len(found) == 0,
        "missing": [],
        "count": 0,
        "truncated": False,
        "rows": [],
    }
    if not found:
        return base
    doc = (args.get("doc") or "").strip()
    region = (args.get("region") or "").strip()
    column = (args.get("column_label") or "").strip()
    monitor = (args.get("monitor_at") or "").strip()
    unit = (args.get("unit") or "").strip()
    rows = []
    for row in found:
        info = by_key.get(norm_key(row["doc_no"]))
        current = validity_of(info or row, on, by_key, successor_of, abolished)
        if doc:
            if norm_key(doc) != norm_key(row["doc_no"]) and norm_key(doc) not in norm_key(row["doc_no"]):
                continue
        elif current != "现行":
            continue
        if region and (row["region"] or "") not in (region, "全国"):
            continue
        if column and (row["column_label"] or "") != column:
            continue
        if monitor and (row["monitor_at"] or "") != monitor:
            continue
        if unit and (row["unit"] or "") != unit:
            continue
        rows.append((row, current))
    missing = []
    if not column:
        missing += _vary(rows, "column_label", lambda item: item[0]["column_label"])
    if not monitor:
        missing += _vary(rows, "monitor_at", lambda item: item[0]["monitor_at"])
    if not unit:
        missing += _vary(rows, "unit", lambda item: item[0]["unit"])
    rows.sort(key=lambda item: (item[0]["doc_no"], item[0]["page_no"] or 0, item[0]["column_label"] or ""))
    shown = rows[:ROW_CAP]
    base.update({
        "not_in_corpus": False,
        "missing": missing,
        "count": len(rows),
        "truncated": len(rows) > ROW_CAP,
        "rows": [_water_row(row, current) for row, current in shown],
    })
    return base


def _water_row(row, current):
    return {
        "doc_no": row["doc_no"],
        "title": row["title"],
        "effective_on": row["effective_on"],
        "validity": current,
        "item": row["pollutant"],
        "subject": "",
        "conditions": {
            "column_label": row["column_label"] or "",
            "monitor_at": row["monitor_at"] or "",
        },
        "operator": row["operator"] or "",
        "value_num": row["value_num"],
        "value_max": row["value_max"],
        "value_text": row["value_text"] or "",
        "unit": row["unit"] or "",
        "page_no": row["page_no"],
        "locator": _locator(row["page_no"], row["column_label"] or ""),
        "source_url": row["source_url"] or "",
    }


def _additive_name_hit(name, cns, ins, item):
    if item in (name, cns, ins):
        return True
    if name.startswith(item + "及其") or name.startswith(item + "(") or name.startswith(item + "（"):
        return True
    inner = re.search(r"包括([^)）]+)", name)
    if inner and item in re.split(r"[、,，]", inner.group(1)):
        return True
    return False


def flavor_name_hit(name, code, fema, item):
    if not item:
        return False
    if item == name or (code and item == code) or (fema and item == fema):
        return True
    if name.startswith(item + "(") or name.startswith(item + "（"):
        return True
    inner = re.search(r"又名([^)）]+)", name or "")
    if inner and item in re.split(r"[、,，]", inner.group(1)):
        return True
    return False


def _flavor_hits(conn, item):
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "flavorings" not in tables or not item:
        return []
    if item in ("香料", "香精", "食品用香料", "食品用香精", "食品用香料、香精"):
        rough = conn.execute(
            """SELECT s.doc_no, s.title, s.effective_on, s.note standard_note, s.pdf_file, s.status,
                      f.list_id, f.list_no, f.code, f.name_zh, f.name_en, f.fema, f.food_code, f.food_name,
                      f.value_num, f.unit, f.value_text, f.note, f.page_no
               FROM flavorings f JOIN standards s ON s.id=f.standard_id
               WHERE f.list_id='表B.1'
               ORDER BY f.food_code"""
        ).fetchall()
        return [_flavor_record(row) for row in rough]
    rough = conn.execute(
        """SELECT s.doc_no, s.title, s.effective_on, s.note standard_note, s.pdf_file, s.status,
                  f.list_id, f.list_no, f.code, f.name_zh, f.name_en, f.fema, f.food_code, f.food_name,
                  f.value_num, f.unit, f.value_text, f.note, f.page_no
           FROM flavorings f JOIN standards s ON s.id=f.standard_id
           WHERE f.list_id!='表B.1'
             AND (f.name_zh=? OR f.code=? OR f.fema=? OR f.name_zh LIKE ? OR f.name_zh LIKE ? OR instr(f.name_zh, ?)>0)""",
        (item, item, item if item.isdigit() else "\x00", item + "(%", item + "（%", "又名" + item),
    ).fetchall()
    return [
        _flavor_record(row)
        for row in rough
        if flavor_name_hit(row["name_zh"] or "", row["code"] or "", row["fema"] or "", item)
    ]


def _flavor_record(row):
    return {
        "doc_no": row["doc_no"],
        "title": row["title"],
        "effective_on": row["effective_on"],
        "note": row["standard_note"] or "",
        "pdf_file": row["pdf_file"] or "",
        "status": row["status"] or "",
        "contaminant": row["name_zh"] or "",
        "parent_path": row["food_code"] or "",
        "food": row["food_name"] or "",
        "value_num": row["value_num"],
        "unit": row["unit"] or "",
        "qualifier": "",
        "footnote": row["note"] or "",
        "page_no": row["page_no"],
        "value_text": row["value_text"] or "",
        "limit_kind": row["list_id"] or "",
        "flavor_list": row["list_id"] or "",
        "flavor_code": row["code"] or "",
        "fema": row["fema"] or "",
        "name_en": row["name_en"] or "",
        "cns": "",
        "func": "",
    }


def _b1_rows(conn, subject):
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "flavorings" not in tables or not subject:
        return []
    rough = conn.execute(
        """SELECT s.doc_no, s.title, s.effective_on, s.note standard_note, s.pdf_file, s.status,
                  f.list_id, f.list_no, f.code, f.name_zh, f.name_en, f.fema, f.food_code, f.food_name,
                  f.value_num, f.unit, f.value_text, f.note, f.page_no
           FROM flavorings f JOIN standards s ON s.id=f.standard_id
           WHERE f.list_id='表B.1' AND (f.food_name=? OR f.food_code=?)""",
        (subject, subject),
    ).fetchall()
    return [_flavor_record(row) for row in rough]


def aid_name_hit(name, item):
    if not item or not name:
        return False
    if item == name or name.startswith(item + "及其") or name.startswith(item + "(") or name.startswith(item + "（"):
        return True
    inner = re.search(r"包括([^)）]+)", name)
    if inner and item in re.split(r"[、,，]", inner.group(1)):
        return True
    return False


def _aid_hits(conn, item):
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "processing_aids" not in tables or not item:
        return []
    rough = conn.execute(
        """SELECT s.doc_no, s.title, s.effective_on, s.note standard_note, s.pdf_file, s.status,
                  a.list_id, a.list_no, a.name_zh, a.name_en, a.func, a.scope, a.source_name, a.donor_name,
                  a.value_num, a.unit, a.value_text, a.qualifier, a.note, a.page_no
           FROM processing_aids a JOIN standards s ON s.id=a.standard_id
           WHERE a.name_zh=? OR a.name_zh LIKE ? OR a.name_zh LIKE ? OR a.name_zh LIKE ? OR instr(a.name_zh, ?)>0""",
        (item, item + "及其%", item + "(%", item + "（%", "包括" + item),
    ).fetchall()
    return [_aid_record(row) for row in rough if aid_name_hit(row["name_zh"] or "", item)]


def _aid_record(row):
    return {
        "doc_no": row["doc_no"],
        "title": row["title"],
        "effective_on": row["effective_on"],
        "note": row["standard_note"] or "",
        "pdf_file": row["pdf_file"] or "",
        "status": row["status"] or "",
        "contaminant": row["name_zh"] or "",
        "parent_path": "",
        "food": "",
        "value_num": row["value_num"],
        "unit": row["unit"] or "",
        "qualifier": row["qualifier"] or "",
        "footnote": row["note"] or "",
        "page_no": row["page_no"],
        "value_text": row["value_text"] or "",
        "limit_kind": row["list_id"] or "",
        "aid_list": row["list_id"] or "",
        "func": row["func"] or "",
        "scope": row["scope"] or "",
        "source_name": row["source_name"] or "",
        "donor_name": row["donor_name"] or "",
        "name_en": row["name_en"] or "",
        "cns": "",
        "flavor_list": "",
        "flavor_code": "",
        "fema": "",
    }


def _additive_hits(conn, item):
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "additive_uses" not in tables:
        return []
    rough = conn.execute(
        """SELECT s.doc_no, s.title, s.effective_on, s.note, s.pdf_file, s.status,
                  a.name_zh contaminant, a.food_code parent_path, a.food_name food,
                  a.value_num, a.unit, a.qualifier, a.footnote, a.page_no,
                  a.value_text, a.limit_kind, a.cns, a.ins, a.func
           FROM additive_uses a JOIN standards s ON s.id = a.standard_id
           WHERE a.name_zh=? OR a.cns=? OR a.ins=?
              OR a.name_zh LIKE ? OR a.name_zh LIKE ? OR a.name_zh LIKE ?
              OR instr(a.name_zh, ?) > 0""",
        (item, item, item, item + "及其%", item + "(%", item + "（%", "包括" + item),
    ).fetchall()
    return [
        row for row in rough
        if _additive_name_hit(row["contaminant"] or "", row["cns"] or "", row["ins"] or "", item)
    ]


def _pesticide_hits(conn, item):
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "pesticide_mrls" not in tables:
        return []
    return conn.execute(
        """SELECT s.doc_no, s.title, s.effective_on, s.note, s.pdf_file, s.status,
                  p.name_zh contaminant, p.food, p.parent_path, p.value_num, p.unit,
                  CASE WHEN p.temporary=1 THEN '临时限量' ELSE '' END qualifier,
                  ifnull(p.residue, '') footnote, p.page_no, '' value_text, p.limit_kind,
                  p.name_en, p.func, p.basis, p.residue residue_def, p.adi_num, p.adi_unit
           FROM pesticide_mrls p JOIN standards s ON s.id=p.standard_id
           WHERE p.name_zh=? OR p.name_en=?""",
        (item, item),
    ).fetchall()


def label_name_hit(stored, query):
    stored = stored or ""
    query = (query or "").strip()
    if not stored or not query:
        return False
    if stored == query:
        return True
    primary = re.split(r"[（(\[]", stored, 1)[0]
    if primary == query:
        return True
    bracket = re.search(r"[（(\[](.+)", stored)
    if not bracket:
        return False
    body = re.sub(r"[)）\]]", "", bracket.group(1))
    for part in re.split(r"[或、]", body):
        if part.strip() == query:
            return True
    return False


def _label_hits(conn, item):
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "label_items" not in tables:
        return []
    rows = conn.execute(
        """SELECT s.doc_no, s.title, s.effective_on, s.note, s.pdf_file, s.status,
                  l.name contaminant, l.list_name food, l.requirement parent_path,
                  NULL value_num, '' unit, l.requirement qualifier, '' footnote, l.page_no,
                  l.detail value_text
           FROM label_items l JOIN standards s ON s.id=l.standard_id"""
    ).fetchall()
    hits = []
    for row in rows:
        if not label_name_hit(row["contaminant"], item):
            continue
        hit = dict(row)
        hit["label_item"] = 1
        hits.append(hit)
    return hits


def _lookup_food(conn, item, args, on):
    standards = [dict(row) for row in conn.execute("SELECT * FROM standards")]
    for row in standards:
        row["scope"] = ""
        row["region"] = "全国"
    by_key, successor_of, replaces, abolished = replacement_index(standards)
    found = list(conn.execute(
        """SELECT s.doc_no, s.title, s.effective_on, s.note, s.pdf_file, s.status,
                  l.contaminant, l.parent_path, l.food, l.value_num, l.unit, l.qualifier, l.footnote, l.page_no
           FROM limits l JOIN standards s ON s.id=l.standard_id
           WHERE l.contaminant=?""",
        (item,),
    ).fetchall())
    found.extend(_additive_hits(conn, item))
    found.extend(_flavor_hits(conn, item))
    found.extend(_aid_hits(conn, item))
    found.extend(_pesticide_hits(conn, item))
    found.extend(_label_hits(conn, item))
    base = {
        "corpus": "食品",
        "item": item,
        "on": on,
        "not_in_corpus": len(found) == 0,
        "missing": [],
        "count": 0,
        "truncated": False,
        "rows": [],
    }
    if not found:
        return base
    doc = (args.get("doc") or "").strip()
    subject = (args.get("subject") or args.get("food") or "").strip()
    rows = []
    future_labels = []
    for row in found:
        info = by_key.get(norm_key(row["doc_no"]))
        current = validity_of(info or row, on, by_key, successor_of, abolished)
        if doc:
            if norm_key(doc) != norm_key(row["doc_no"]) and norm_key(doc) not in norm_key(row["doc_no"]):
                continue
        elif current != "现行":
            if "label_item" in row.keys() and row["label_item"]:
                future_labels.append(row["doc_no"])
            continue
        code = row["parent_path"] if "limit_kind" in row.keys() else ""
        flavor = row["flavor_list"] if "flavor_list" in row.keys() else ""
        aid = row["aid_list"] if "aid_list" in row.keys() else ""
        if subject and flavor not in ("表B.2", "表B.3") and aid not in ("表C.1", "表C.2", "表C.3"):
            if (row["food"] or "") != subject and code != subject:
                continue
        rows.append((row, current))
    if subject and any(
        ("flavor_list" in item[0].keys() and item[0]["flavor_list"] in ("表B.2", "表B.3", "表B.1注"))
        for item in rows
    ):
        seen = {
            (item[0]["food"], item[0]["parent_path"])
            for item in rows
            if "flavor_list" in item[0].keys() and item[0]["flavor_list"] == "表B.1"
        }
        for ban in _b1_rows(conn, subject):
            if (ban["food"], ban["parent_path"]) in seen:
                continue
            info = by_key.get(norm_key(ban["doc_no"]))
            rows.append((ban, validity_of(info or ban, on, by_key, successor_of, abolished)))
    if not rows and future_labels and not doc:
        base["missing"] = ["尚未实施"]
        base["note"] = "指定 doc 可以查看标示项目。2011 版没有录入，查不到不是没有标签要求。"
        base["not_in_corpus"] = True
        return base
    missing = []
    if not subject:
        missing += _vary(rows, "food", lambda item: item[0]["food"])
    rows.sort(key=lambda item: (item[0]["doc_no"], item[0]["food"] or "", item[0]["page_no"] or 0))
    shown = rows[:ROW_CAP]
    exceptions = _exception_map(conn)
    views = []
    for row, current in shown:
        view = _food_row(row, current)
        cited = exception_numbers(view["subject"])
        if cited and exceptions:
            view["conditions"]["excluded"] = [exceptions[number] for number in cited if number in exceptions]
        views.append(view)
    base.update({
        "not_in_corpus": False,
        "missing": missing,
        "count": len(rows),
        "truncated": len(rows) > ROW_CAP,
        "rows": views,
    })
    return base


def exception_numbers(text):
    match = re.search(r"编号为(.+?)的食品", text or "")
    if not match:
        return []
    numbers = []
    for part in re.split(r"[、,，]", match.group(1)):
        part = part.strip()
        span = re.match(r"^(\d+)\s*[~～\-—至到]+\s*(\d+)$", part)
        if span:
            start, end = int(span.group(1)), int(span.group(2))
            numbers.extend(range(min(start, end), max(start, end) + 1))
        elif re.fullmatch(r"\d+", part):
            numbers.append(int(part))
    return numbers


def _exception_map(conn):
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "additive_exceptions" not in tables:
        return {}
    return {
        row["list_no"]: {
            "list_no": row["list_no"],
            "food_code": row["food_code"],
            "food_name": row["food_name"],
        }
        for row in conn.execute(
            "SELECT list_no, food_code, food_name FROM additive_exceptions ORDER BY list_no"
        )
    }


def _food_row(row, current):
    keys = row.keys()
    number = row["value_num"]
    phrase = row["value_text"] if "value_text" in keys and row["value_text"] else ""
    text = phrase
    if number is not None:
        text = str(int(number)) if float(number) == int(number) else ("%.10f" % number).rstrip("0").rstrip(".")
        if row["unit"]:
            text += " " + row["unit"]
    conditions = {
        "food": row["food"] or "",
        "parent_path": row["parent_path"] or "",
        "qualifier": row["qualifier"] or "",
        "footnote": row["footnote"] or "",
    }
    if "limit_kind" in keys and row["limit_kind"]:
        conditions["limit_kind"] = row["limit_kind"]
        conditions["food_code"] = row["parent_path"] or ""
    if "cns" in keys and row["cns"]:
        conditions["cns"] = row["cns"]
    if "func" in keys and row["func"]:
        conditions["func"] = row["func"]
    if "residue_def" in keys and row["residue_def"]:
        conditions["residue"] = row["residue_def"]
    if "basis" in keys and row["basis"]:
        conditions["basis"] = row["basis"]
    if "adi_num" in keys and row["adi_num"] is not None:
        conditions["adi"] = (str(row["adi_num"]) + " " + (row["adi_unit"] or "")).strip()
    if "name_en" in keys and row["name_en"] and "flavor_list" not in keys and "aid_list" not in keys:
        conditions["name_en"] = row["name_en"]
    if "aid_list" in keys and row["aid_list"]:
        conditions["list_id"] = row["aid_list"]
        if row["func"]:
            conditions["func"] = row["func"]
        if row["scope"]:
            conditions["scope"] = row["scope"]
        if row["source_name"]:
            conditions["source"] = row["source_name"]
        if row["donor_name"]:
            conditions["donor"] = row["donor_name"]
        if row["name_en"]:
            conditions["name_en"] = row["name_en"]
    if "flavor_list" in keys and row["flavor_list"]:
        conditions["list_id"] = row["flavor_list"]
        if row["flavor_code"]:
            conditions["code"] = row["flavor_code"]
        if row["fema"]:
            conditions["fema"] = row["fema"]
        if row["name_en"]:
            conditions["name_en"] = row["name_en"]
    return {
        "doc_no": row["doc_no"],
        "title": row["title"],
        "effective_on": row["effective_on"],
        "validity": current,
        "item": row["contaminant"],
        "subject": row["food"] or "",
        "conditions": conditions,
        "operator": "le" if number is not None else "",
        "value_num": number,
        "value_max": None,
        "value_text": phrase,
        "unit": row["unit"] or "",
        "limit": text,
        "page_no": row["page_no"],
        "locator": _locator(row["page_no"], ""),
        "source_url": FOOD_SOURCE,
    }


def documents(conn, food_conn, doc, on_raw, cosmetic_conn=None, eee_conn=None, fire_conn=None):
    on, error = parse_on(on_raw)
    if error:
        return {"error": error, "missing": ["on"]}, 400
    if not (doc or "").strip():
        return {"error": "要填写文件号", "missing": ["doc"]}, 400
    water = []
    if conn is not None:
        water = [dict(row) for row in conn.execute("SELECT * FROM standards")]
    food_rows = []
    if food_conn is not None:
        food_rows = [dict(row) for row in food_conn.execute("SELECT * FROM standards")]
        for row in food_rows:
            row["scope"] = ""
            row["region"] = "全国"
            row.setdefault("source_url", "")
    cosmetic_rows = []
    if cosmetic_conn is not None:
        cosmetic_rows = [dict(row) for row in cosmetic_conn.execute("SELECT * FROM standards")]
        for row in cosmetic_rows:
            row["scope"] = "化妆品"
            row["region"] = row.get("region") or "全国"
            row.setdefault("source_url", "")
    eee_rows = []
    if eee_conn is not None:
        eee_rows = [dict(row) for row in eee_conn.execute("SELECT * FROM standards")]
        for row in eee_rows:
            row["scope"] = "电子电器"
            row["region"] = row.get("region") or "全国"
            row.setdefault("source_url", "")
    fire_rows = []
    if fire_conn is not None:
        fire_rows = [dict(row) for row in fire_conn.execute("SELECT * FROM standards")]
        for row in fire_rows:
            row["scope"] = "消防"
            row["region"] = row.get("region") or "全国"
            row.setdefault("source_url", "")
    combined = water + food_rows + cosmetic_rows + eee_rows + fire_rows
    by_key, successor_of, replaces, abolished = replacement_index(combined)
    chosen = match_documents(combined, doc.strip(), by_key)
    if len(chosen) > 1:
        return {
            "error": "文件号对上了多份，请用完整文件号",
            "missing": ["doc"],
            "on": on,
            "matches": [row["doc_no"] for row in chosen[:30]],
            "documents": [],
        }, 400
    views = []
    for row in chosen:
        food = row in food_rows or row["doc_no"] in {item["doc_no"] for item in food_rows}
        views.append(document_view(row, on, by_key, successor_of, replaces, abolished, food))
    return {
        "on": on,
        "not_in_corpus": len(views) == 0,
        "documents": views,
    }, 200


def judge_row(row, measured):
    op = row["operator"] if "operator" in row.keys() else ""
    number = row["value_num"]
    status = "未判断"
    if op == "le" and number is not None:
        status = "符合" if measured <= number else "不符合"
    elif op == "lt" and number is not None:
        status = "符合" if measured < number else "不符合"
    elif op == "ge" and number is not None:
        status = "符合" if measured >= number else "不符合"
    elif op == "gt" and number is not None:
        status = "符合" if measured > number else "不符合"
    elif op == "between" and number is not None and row["value_max"] is not None:
        status = "符合" if number <= measured <= row["value_max"] else "不符合"
    elif op == "eq" and number is not None:
        status = "符合" if measured == number else "不符合"
    return status


def check(conn, food_conn, pollutant, doc, raw_value, cosmetic_conn=None, eee_conn=None, fire_conn=None):
    if not (doc or "").strip():
        return {"error": "要指定文件号，一次只比较这一份", "missing": ["doc"]}, 400
    try:
        measured = float((raw_value or "").strip())
    except ValueError:
        return {"error": "实测值要是数字", "missing": ["value"]}, 400
    if not (pollutant or "").strip():
        return {"error": "要填写污染物", "missing": ["pollutant"]}, 400
    payload, code = documents(conn, food_conn, doc, "", cosmetic_conn, eee_conn, fire_conn)
    if code != 200:
        return payload, code
    if not payload["documents"]:
        return {"error": "库里没有这份文件", "not_in_corpus": True, "doc": doc.strip()}, 404
    chosen = payload["documents"][0]
    if chosen["corpus"] == "消防":
        results = []
        if _fire_has_clauses(fire_conn):
            found = fire_conn.execute(
                """SELECT c.article, c.item, c.condition, c.operator, c.value_num, c.value_max,
                          c.value_text, c.unit, c.page_no
                   FROM clauses c JOIN standards s ON s.id=c.standard_id
                   WHERE s.doc_no=? AND (c.article=? OR c.item LIKE ? OR c.condition LIKE ? OR c.value_text LIKE ?)
                   ORDER BY c.page_no, c.id""",
                (chosen["doc_no"], pollutant.strip(), "%" + pollutant.strip() + "%", "%" + pollutant.strip() + "%", "%" + pollutant.strip() + "%"),
            ).fetchall()
            for row in found:
                results.append({
                    "doc_no": chosen["doc_no"],
                    "pollutant": row["item"] or pollutant.strip(),
                    "column_label": row["article"] or "",
                    "monitor_at": row["condition"] or "",
                    "operator": row["operator"] or "",
                    "value_num": row["value_num"],
                    "value_max": row["value_max"],
                    "value_text": row["value_text"] or "",
                    "unit": row["unit"] or "",
                    "page_no": row["page_no"],
                    "measured": measured,
                    "status": judge_row(row, measured) if row["operator"] and row["value_num"] is not None else "未判断",
                })
        return {
            "doc_no": chosen["doc_no"],
            "validity": chosen["validity"],
            "pollutant": pollutant.strip(),
            "measured": measured,
            "results": results,
            "note": "" if results else "没有对上的条款，不能判断符合或不符合。没对上不等于没有防火要求。",
        }, 200
    names, resolved = _names(conn, pollutant.strip(), chosen["corpus"])
    if chosen["corpus"] == "电子电器":
        rows = []
        if eee_conn is not None:
            standard = eee_conn.execute("SELECT id FROM standards WHERE doc_no=?", (chosen["doc_no"],)).fetchone()
            rows = eee_conn.execute(
                """SELECT name_zh pollutant, abbr column_label, '各均质材料' monitor_at, 'le' operator,
                          value_num, NULL value_max, '' value_text, unit, page_no
                   FROM substances
                   WHERE standard_id=? AND (name_zh=? OR abbr=? OR cas=? OR name_en=?)""",
                (standard["id"], pollutant.strip(), pollutant.strip(), pollutant.strip(), pollutant.strip()),
            ).fetchall()
    elif chosen["corpus"] == "化妆品":
        rows = []
        if cosmetic_conn is not None:
            standard = cosmetic_conn.execute("SELECT id FROM standards WHERE doc_no=?", (chosen["doc_no"],)).fetchone()
            rows = cosmetic_conn.execute(
                """SELECT name_zh pollutant, list_name column_label, '' monitor_at,
                          CASE WHEN value_num IS NULL THEN '' ELSE 'le' END operator,
                          value_num, NULL value_max,
                          CASE WHEN list_name LIKE '禁用%' THEN '禁用' ELSE max_text END value_text,
                          unit, page_no,
                          list_name food, '' parent_path, '' qualifier, label_text footnote
                   FROM ingredients
                   WHERE standard_id=? AND (name_zh=? OR name_en=? OR (inci!='' AND inci=?))
                     AND ifnull(effective_on,'')<=date('now')
                     AND (ifnull(superseded_on,'')='' OR superseded_on>date('now'))""",
                (standard["id"], pollutant.strip(), pollutant.strip(), pollutant.strip()),
            ).fetchall()
    elif chosen["corpus"] == "食品":
        standard = food_conn.execute("SELECT id FROM standards WHERE doc_no=?", (chosen["doc_no"],)).fetchone()
        rows = food_conn.execute(
            """SELECT contaminant pollutant, '' column_label, '' monitor_at, 'le' operator,
                      value_num, NULL value_max, '' value_text, unit, page_no, food, parent_path, qualifier, footnote
               FROM limits WHERE standard_id=? AND contaminant=?""",
            (standard["id"], pollutant.strip()),
        ).fetchall()
        if not rows:
            rows = []
            for row in _additive_hits(food_conn, pollutant.strip()):
                if row["doc_no"] != chosen["doc_no"]:
                    continue
                number = row["value_num"]
                rows.append({
                    "pollutant": row["contaminant"],
                    "column_label": row["limit_kind"] or "",
                    "monitor_at": "",
                    "operator": "le" if number is not None else "",
                    "value_num": number,
                    "value_max": None,
                    "value_text": row["value_text"] or "",
                    "unit": row["unit"] or "",
                    "page_no": row["page_no"],
                    "food": row["food"],
                    "parent_path": row["parent_path"],
                    "qualifier": row["qualifier"],
                    "footnote": row["footnote"],
                })
            for row in _aid_hits(food_conn, pollutant.strip()):
                if row["doc_no"] != chosen["doc_no"]:
                    continue
                number = row["value_num"]
                rows.append({
                    "pollutant": row["contaminant"],
                    "column_label": row["limit_kind"] or "",
                    "monitor_at": "",
                    "operator": "le" if number is not None else "",
                    "value_num": number,
                    "value_max": None,
                    "value_text": row["value_text"] or "",
                    "unit": row["unit"] or "",
                    "page_no": row["page_no"],
                    "food": row["scope"] or row["source_name"] or "",
                    "parent_path": row["parent_path"],
                    "qualifier": row["qualifier"],
                    "footnote": row["footnote"],
                })
            for row in _pesticide_hits(food_conn, pollutant.strip()):
                if row["doc_no"] != chosen["doc_no"]:
                    continue
                number = row["value_num"]
                rows.append({
                    "pollutant": row["contaminant"],
                    "column_label": row["limit_kind"] or "",
                    "monitor_at": "",
                    "operator": "le" if number is not None else "",
                    "value_num": number,
                    "value_max": None,
                    "value_text": row["basis"] or "",
                    "unit": row["unit"] or "",
                    "page_no": row["page_no"],
                    "food": row["food"],
                    "parent_path": row["parent_path"],
                    "qualifier": row["qualifier"],
                    "footnote": row["footnote"],
                })
            for row in _flavor_hits(food_conn, pollutant.strip()):
                if row["doc_no"] != chosen["doc_no"]:
                    continue
                number = row["value_num"]
                rows.append({
                    "pollutant": row["contaminant"],
                    "column_label": row["limit_kind"] or "",
                    "monitor_at": "",
                    "operator": "le" if number is not None else "",
                    "value_num": number,
                    "value_max": None,
                    "value_text": row["value_text"] or "",
                    "unit": row["unit"] or "",
                    "page_no": row["page_no"],
                    "food": row["food"],
                    "parent_path": row["parent_path"],
                    "qualifier": row["qualifier"],
                    "footnote": row["footnote"],
                })
            for row in _label_hits(food_conn, pollutant.strip()):
                if row["doc_no"] != chosen["doc_no"]:
                    continue
                rows.append({
                    "pollutant": row["contaminant"],
                    "column_label": "",
                    "monitor_at": "",
                    "operator": "",
                    "value_num": None,
                    "value_max": None,
                    "value_text": row["value_text"] or "",
                    "unit": "",
                    "page_no": row["page_no"],
                    "food": row["food"],
                    "parent_path": row["parent_path"],
                    "qualifier": row["qualifier"],
                    "footnote": "",
                })
    else:
        marks = ",".join("?" * len(names))
        rows = conn.execute(
            """SELECT l.pollutant, l.column_label, l.monitor_at, l.operator, l.value_num, l.value_max,
                      l.value_text, l.unit, l.page_no
               FROM limits l JOIN standards s ON s.id=l.standard_id
               WHERE s.doc_no=? AND l.pollutant IN (%s)""" % marks,
            [chosen["doc_no"]] + list(names),
        ).fetchall()
    results = []
    for row in rows:
        item = {
            "doc_no": chosen["doc_no"],
            "pollutant": row["pollutant"],
            "column_label": row["column_label"] or "",
            "monitor_at": row["monitor_at"] or "",
            "operator": row["operator"] or "",
            "value_num": row["value_num"],
            "value_max": row["value_max"],
            "value_text": row["value_text"] or "",
            "unit": row["unit"] or "",
            "page_no": row["page_no"],
            "measured": measured,
            "status": judge_row(row, measured),
        }
        if chosen["corpus"] == "食品":
            item["food"] = row["food"] if "food" in row.keys() else ""
            if item["value_num"] is not None:
                item["operator"] = "le"
                item["status"] = judge_row(item, measured)
            else:
                item["operator"] = ""
                item["status"] = "未判断"
        results.append(item)
    return {
        "doc_no": chosen["doc_no"],
        "validity": chosen["validity"],
        "pollutant": resolved,
        "measured": measured,
        "results": results,
    }, 200
