# -*- coding: utf-8 -*-
"""按执行顺序挑限值。

地方标准先于国家标准。同一地方里，流域或区域先于行业，行业先于综合。
国家标准里，行业先于综合。地方标准没有写出的项目，才看下一位。
适用栏不同或单位不同的行分开列，不比大小，也不收成一个数。
"""

WATER_KEYS = ("水污染物", "污水", "废水", "尾水", "流域")
AIR_KEYS = ("大气", "挥发性", "锅炉", "油烟", "恶臭", "炉窑", "窑炉")
WATERSHED_KEYS = ("流域", "库区", "海域", "海区")
GENERAL_KEYS = ("综合排放", "排放限值", "污水综合")
SPELLING = {"非甲烷总烃": "NMHC", "NMHC": "非甲烷总烃"}
# 查询时一并读取。库里的名称不改写。磷酸盐（以P计）不在这里。
EQUIVALENT_NAMES = (
    ("氨氮", "氨氮（以N计）", "氨氮(以N计)"),
    ("总磷", "总磷（以P计）", "总磷(以P计)"),
)
TIER_RANK = {"地方流域或区域": 1, "地方行业": 2, "地方综合": 3, "国家行业": 4, "国家综合": 5}
DUAL_DOCS = (
    "GB 31573-2015",
    "GB 31570-2015",
    "GB 31574-2015",
    "GB 31572-2015",
    "GB 30484-2013",
    "GB 20426-2006",
)
ROW_SHOW = 40
CONFIRM_SHOW = 20
LOWER_EXTRA = 12
GAP_SHOW = 10


def _air_concentration(unit):
    key = (unit or "").replace("³", "3").replace(" ", "").casefold()
    return key in {"mg/m3", "ngteq/m3", "ng-teq/m3"} or (unit or "") == "kg/t产品"


def infer_medium(scope, title, unit_map, doc_no=""):
    units = unit_map or {}
    if doc_no in DUAL_DOCS:
        air = any(_air_concentration(unit) and count for unit, count in units.items())
        water = any(unit in ("mg/L", "Bq/L") and count for unit, count in units.items())
        if air and water:
            return "混合"
    if scope == "国家水":
        return "水"
    if scope == "国家大气":
        return "大气"
    if scope != "地方排放":
        return ""
    text = title or ""
    air = any(key in text for key in AIR_KEYS)
    water = any(key in text for key in WATER_KEYS) or ("铊" in text)
    if air and not water:
        return "大气"
    if water and not air:
        return "水"
    water_n = sum(unit_map.get(unit, 0) for unit in ("mg/L", "个/L", "μg/L", "ug/L"))
    air_n = sum(unit_map.get(unit, 0) for unit in ("mg/m³", "mg/m3", "mg/标准立方米"))
    if water_n and not air_n:
        return "水"
    if air_n and not water_n:
        return "大气"
    if water_n and air_n:
        return "混合"
    return ""


def infer_tier(title):
    text = title or ""
    if any(key in text for key in WATERSHED_KEYS):
        return "watershed"
    if any(key in text for key in GENERAL_KEYS):
        return "general"
    return "industry"


def short_title(title):
    text = title or ""
    if " · " in text:
        return text.split(" · ", 1)[1]
    return text


def lookup_names(name):
    for group in EQUIVALENT_NAMES:
        if name in group:
            return list(group)
    return [name]


def _existing_in_group(conn, raw):
    for group in EQUIVALENT_NAMES:
        if raw not in group:
            continue
        return [
            item for item in group
            if conn.execute("SELECT 1 FROM elements WHERE name=?", (item,)).fetchone()
        ]
    return None


def resolve_pollutant(conn, text):
    raw = (text or "").strip()
    if not raw:
        return "", "请填写污染物。"
    found = conn.execute("SELECT name FROM elements WHERE name=?", (raw,)).fetchone()
    if found:
        return found["name"], ""
    names = set()
    for row in conn.execute("SELECT name FROM elements"):
        if row["name"].casefold() == raw.casefold():
            names.add(row["name"])
    for row in conn.execute("SELECT alias, name FROM aliases"):
        if row["alias"] == raw or row["alias"].casefold() == raw.casefold():
            names.add(row["name"])
    if len(names) == 1:
        return next(iter(names)), ""
    grouped = _existing_in_group(conn, raw)
    if grouped:
        return grouped[0], ""
    return "", "没有这个污染物名称。缩写只认已经登记的，例如 COD。磷酸盐（以P计）和总磷是两项。"


def load_standards(conn):
    unit_map = {}
    for row in conn.execute("SELECT standard_id, unit, COUNT(*) n FROM limits GROUP BY standard_id, unit"):
        unit_map.setdefault(row["standard_id"], {})[row["unit"] or ""] = row["n"]
    standards = []
    for row in conn.execute("SELECT * FROM standards"):
        item = dict(row)
        item["medium"] = infer_medium(
            item.get("scope") or "",
            item.get("title") or "",
            unit_map.get(item["id"], {}),
            item.get("doc_no") or "",
        )
        item["tier"] = infer_tier(item.get("title") or "")
        item["label"] = short_title(item.get("title") or "")
        standards.append(item)
    return standards


def _pick(items, raw):
    if raw is None or str(raw).strip() == "":
        return None, ""
    token = str(raw).strip()
    if not token.isdigit():
        return None, "所选标准无效，已按未指定处理。"
    for item in items:
        if str(item["id"]) == token:
            return item, ""
    return None, "所选标准不在当前范围和介质里，已按未指定处理。"


def _name_args(pollutant):
    if isinstance(pollutant, (list, tuple)):
        names = list(pollutant)
    else:
        names = lookup_names(pollutant)
    marks = ",".join("?" * len(names))
    return names, marks


def _dual_clause(medium):
    """六部水气标准按行区分介质。其他标准不筛。"""
    if medium not in ("水", "大气"):
        return "", []
    marks = ",".join("?" * len(DUAL_DOCS))
    air = """(
        lower(replace(replace(ifnull(unit,''), '³', '3'), ' ', '')) IN ('mg/m3', 'ngteq/m3', 'ng-teq/m3')
        OR ifnull(unit,'')='kg/t产品'
        OR ifnull(monitor_at,'') LIKE '%排气%'
        OR ifnull(column_label,'') LIKE '%大气%'
        OR ifnull(column_label,'') LIKE '%除尘%'
        OR ifnull(monitor_at,'') LIKE '%除尘%'
        OR ifnull(pollutant,'') LIKE '%排气量%'
        OR ifnull(pollutant,'') LIKE '%非甲烷总烃排放量%'
        OR ifnull(pollutant,'') LIKE '%氯化氢排放量%'
    )"""
    outside = "standard_id NOT IN (SELECT id FROM standards WHERE doc_no IN (%s))" % marks
    if medium == "大气":
        clause = " AND (%s OR %s)" % (outside, air)
    else:
        clause = " AND (%s OR NOT %s)" % (outside, air)
    return clause, list(DUAL_DOCS)


def _stats_for(conn, pollutant, medium=""):
    names, marks = _name_args(pollutant)
    clause, extra = _dual_clause(medium)
    stats = {}
    sql = """SELECT standard_id sid, COUNT(*) n, COUNT(DISTINCT column_label) cols,
                    COUNT(DISTINCT unit) units,
                    MIN(CASE WHEN page_no>0 THEN page_no END) page_from,
                    MAX(CASE WHEN page_no>0 THEN page_no END) page_to
             FROM limits WHERE pollutant IN (%s) %s GROUP BY standard_id""" % (marks, clause)
    for row in conn.execute(sql, [*names, *extra]):
        stats[row["sid"]] = {
            "count": row["n"],
            "cols": row["cols"],
            "multi_column": row["cols"] > 1,
            "multi_unit": row["units"] > 1,
            "page_from": row["page_from"],
            "page_to": row["page_to"],
            "units": [],
        }
    for row in conn.execute(
        "SELECT standard_id sid, unit FROM limits WHERE pollutant IN (%s) %s GROUP BY standard_id, unit ORDER BY unit" % (marks, clause),
        [*names, *extra],
    ):
        stats[row["sid"]]["units"].append(row["unit"] if row["unit"] else "未写单位")
    return stats


def _brief(std, stat):
    return {
        "id": std["id"],
        "doc_no": std["doc_no"],
        "title": std["title"],
        "label": std["label"],
        "tier": std["tier"],
        "status": std.get("status") or "",
        "count": stat["count"] if stat else 0,
        "units": stat["units"] if stat else [],
        "multi_column": stat["multi_column"] if stat else False,
        "multi_unit": stat["multi_unit"] if stat else False,
        "page_from": stat["page_from"] if stat else None,
        "page_to": stat["page_to"] if stat else None,
    }


def _rows(conn, sid, pollutant, medium=""):
    names, marks = _name_args(pollutant)
    clause, extra = _dual_clause(medium)
    sql = """SELECT pollutant, column_label, monitor_at, operator, value_num, value_max,
                    value_text, unit, page_no
             FROM limits WHERE standard_id=? AND pollutant IN (%s) %s
             ORDER BY page_no, id LIMIT ?""" % (marks, clause)
    return [dict(row) for row in conn.execute(sql, (sid, *names, *extra, ROW_SHOW))]


def _option(std):
    return {"id": std["id"], "doc_no": std["doc_no"], "title": std["title"], "label": std["label"]}


def _cap(items, limit):
    if len(items) <= limit:
        return items, 0
    return items[:limit], len(items) - limit


def _group(text, items, stats, limit=CONFIRM_SHOW):
    briefs = [_brief(item, stats[item["id"]]) for item in items]
    shown, more = _cap(briefs, limit)
    return {"text": text, "items": shown, "more": more}


def _pin_general(items):
    pinned = [item for item in items if item["tier"] == "general"]
    rest = [item for item in items if item["tier"] != "general"]
    shown_rest, more = _cap(rest, LOWER_EXTRA)
    return pinned + shown_rest, more


def build(conn, medium, region, pollutant, watershed_id, industry_id, national_id):
    medium = medium if medium in ("水", "大气") else ""
    region = (region or "").strip()
    standards = load_standards(conn)
    notes = []
    if medium == "大气":
        have = [
            item["doc_no"] for item in standards
            if item["doc_no"] in DUAL_DOCS and item.get("medium") != "混合"
        ]
        if have:
            notes.append(
                "有 %d 部水、气都有限值的国家行业标准，大气表还没有拆全，查大气时不会用到它们。"
                % len(have)
            )
    if medium not in ("水", "大气"):
        return _blank("介质只分水和大气。", notes)
    if not region:
        return _blank("请选择范围。", notes)

    def same_medium(item):
        return item["medium"] in (medium, "混合")

    local = [
        item for item in standards
        if item["region"] == region and item["status"] == "extracted" and same_medium(item) and item["scope"] == "地方排放"
    ]
    national = [
        item for item in standards
        if item["region"] == "全国" and item["status"] == "extracted"
        and item.get("scope") in ("国家水", "国家大气")
        and item["medium"] in (medium, "混合")
    ]
    watersheds = [item for item in local if item["tier"] == "watershed"]
    industries = [item for item in local if item["tier"] == "industry"]
    generals = [item for item in local if item["tier"] == "general"]
    national_industries = [item for item in national if item["tier"] == "industry"]
    national_generals = [item for item in national if item["tier"] == "general"]

    resolved, error = resolve_pollutant(conn, pollutant)
    options = {
        "watersheds": [_option(item) for item in watersheds],
        "industries": [_option(item) for item in industries],
        "nationals": [],
    }
    if error:
        return {
            "ready": bool((pollutant or "").strip()),
            "error": error if (pollutant or "").strip() else "",
            "pollutant": "",
            "query": (pollutant or "").strip(),
            "medium": medium,
            "region": region,
            "notes": notes,
            "options": options,
            "gap": None,
            "confirms": [],
            "misses": [],
            "execute": None,
            "others": [],
            "lower": None,
            "spelling": None,
            "empty": "",
        }

    if resolved != (pollutant or "").strip():
        notes.insert(0, "「%s」按已登记的缩写对应「%s」。" % ((pollutant or "").strip(), resolved))

    names = lookup_names(resolved)
    stored = [
        row["pollutant"] for row in conn.execute(
            "SELECT DISTINCT pollutant FROM limits WHERE pollutant IN (%s) ORDER BY pollutant" % ",".join("?" * len(names)),
            names,
        )
    ]
    extra = [item for item in stored if item != resolved]
    if extra:
        text = "「%s」同时对上原文写成%s的行。库里的名称没有改。" % (
            resolved, "、".join("「%s」" % item for item in extra)
        )
        if resolved in EQUIVALENT_NAMES[1]:
            text += "磷酸盐（以P计）不在其中。"
        notes.append(text)

    stats = _stats_for(conn, names, medium)
    options["nationals"] = [_option(item) for item in national_industries if item["id"] in stats]

    selected_ws, note_ws = _pick(watersheds, watershed_id)
    selected_ind, note_ind = _pick(industries, industry_id)
    selected_nat, note_nat = _pick([item for item in national_industries if item["id"] in stats], national_id)
    for note in (note_ws, note_ind, note_nat):
        if note:
            notes.append(note)

    pending = [
        item for item in standards
        if item["region"] == region and item["scope"] == "地方排放" and item["status"] != "extracted"
        and item["medium"] in (medium, "混合", "")
    ]
    pending.sort(key=lambda item: (
        0 if item.get("status") == "downloaded" else 1,
        0 if item["medium"] in (medium, "混合") else 1,
        item.get("doc_no") or "",
    ))
    gap_items = [_brief(item, None) for item in pending]
    gap_shown, gap_more = _cap(gap_items, GAP_SHOW)
    gap = None
    if gap_items:
        known = sum(1 for item in pending if item["medium"] in (medium, "混合"))
        unknown = sum(1 for item in pending if item["medium"] == "")
        parts = []
        if known:
            parts.append("其中 %d 份从名称看属于这个介质" % known)
        if unknown:
            parts.append("%d 份从名称看不出是水还是大气" % unknown)
        gap = {
            "text": "这个范围还有 %d 份地方排放标准没有提取出限值，%s。下面的数字不能代替它们。"
            % (len(gap_items), "，".join(parts) if parts else "介质未逐份判断"),
            "items": gap_shown,
            "more": gap_more,
        }

    def hit(items):
        return [item for item in items if item["id"] in stats]

    confirms = []
    misses = []
    others = []
    execute_stds = []
    execute_tier = ""
    stopped = False

    def add_confirm(text, items):
        shown, more = _cap([_brief(item, stats[item["id"]]) for item in items], CONFIRM_SHOW)
        confirms.append({"text": text, "items": shown, "more": more})

    if selected_ws:
        if selected_ws["id"] in stats:
            execute_stds = [selected_ws]
            execute_tier = "地方流域或区域"
            stopped = True
        else:
            misses.append("%s 没有%s。" % (selected_ws["doc_no"], resolved))
        rest = [item for item in hit(watersheds) if item["id"] != selected_ws["id"]]
        if rest:
            if stopped:
                others.append(_group("其他流域或区域标准只在对应范围内执行，这次没有用。", rest, stats))
            else:
                add_confirm("所选流域标准没有这个项目。下列其他流域或区域标准有。若实际位于那些范围内，用它们，不用后面的数。", rest)
    else:
        found = hit(watersheds)
        if found:
            add_confirm("这些流域或区域标准写了这个项目。在对应范围内它们优先。没有指定时，后面的数不能当作这些范围内该执行的数。", found)

    if not stopped:
        if selected_ind:
            if selected_ind["id"] in stats:
                execute_stds = [selected_ind]
                execute_tier = "地方行业"
                stopped = True
            else:
                misses.append("%s 没有%s。" % (selected_ind["doc_no"], resolved))
            rest = [item for item in hit(industries) if item["id"] != selected_ind["id"]]
            if rest:
                if stopped:
                    others.append(_group("其他地方行业标准只在对应行业执行，这次没有用。", rest, stats))
                else:
                    add_confirm("所选地方行业标准没有这个项目。下列其他地方行业标准有。若属于那些行业，用它们，不用后面的数。", rest)
        else:
            found = hit(industries)
            if found:
                add_confirm("这些地方行业标准写了这个项目。属于该行业时，它们优先于综合标准。没有指定时，后面的数不能当作这些行业里该执行的数。", found)

    if not stopped:
        found = hit(generals)
        if found:
            execute_stds = found
            execute_tier = "地方综合"
            stopped = True
        elif generals:
            misses.append("已提取的地方综合标准没有%s：%s。" % (resolved, "、".join(item["doc_no"] for item in generals)))

    if not stopped:
        if selected_nat:
            if selected_nat["id"] in stats:
                execute_stds = [selected_nat]
                execute_tier = "国家行业"
                stopped = True
            else:
                misses.append("%s 没有%s。" % (selected_nat["doc_no"], resolved))
            rest = [item for item in hit(national_industries) if item["id"] != selected_nat["id"]]
            if rest and not stopped:
                add_confirm("所选国家行业标准没有这个项目。下列其他国家行业标准有，它们优先于国家综合标准。", rest)
            elif rest and stopped:
                others.append(_group("其他国家行业标准只在对应行业执行，这次没有用。", rest, stats))
        else:
            found = hit(national_industries)
            if found:
                add_confirm("这些国家行业标准写了这个项目，优先于国家综合标准。没有指定行业时，不能把综合标准当成该执行的数。", found)

    if not stopped:
        found = hit(national_generals)
        if found:
            execute_stds = found
            execute_tier = "国家综合"
            stopped = True

    pool = watersheds + industries + generals + national_industries + national_generals
    spelling = _spelling(conn, resolved, pool, region, TIER_RANK.get(execute_tier), medium)
    execute = None
    if execute_stds:
        reasons = []
        if confirms:
            reasons.append("还有更优先的标准没有指定")
        if gap:
            reasons.append("本省还有未提取的排放标准")
        if spelling and spelling["higher"]:
            reasons.append("还有标准把同一项目写成「%s」，那些若适用则更优先，本次没有并进来" % spelling["other"])
        if spelling and spelling["same"]:
            reasons.append("同一顺位还有写成「%s」的标准，没有并进来" % spelling["other"])
        conditional = bool(reasons)
        if conditional:
            heading = "下面是「%s」里的限值。%s，所以这还不是可以单独拿去执行的数。" % (execute_tier, "；".join(reasons))
        else:
            heading = "该执行的限值在「%s」。" % execute_tier
        together = ""
        if len(execute_stds) > 1:
            together = "同一顺位有 %d 份标准，都列出来，不判断哪一份更严，也不合成一个数。" % len(execute_stds)
        packed = []
        for item in execute_stds:
            stat = stats[item["id"]]
            brief = _brief(item, stat)
            brief["rows"] = _rows(conn, item["id"], names, medium)
            brief["shown"] = len(brief["rows"])
            remarks = []
            if stat["multi_column"]:
                remarks.append("适用栏不同，要按排放去向、时段或规模选用，这里不收成一个数。")
            if stat["multi_unit"]:
                remarks.append("单位不同，不是同一种限值，不能放在一起比。")
            if item["doc_no"] in DUAL_DOCS and item["medium"] == "混合":
                remarks.append("这份标准同时有水和大气限值。这里只列出本次查询这种介质的行。")
            elif item["medium"] == "混合":
                remarks.append("这份标准的名称没有写明只适用于水或大气。")
            brief["remarks"] = remarks
            packed.append(brief)
        execute = {"conditional": conditional, "tier": execute_tier, "heading": heading, "together": together, "standards": packed}

    winner_ids = {item["id"] for item in execute_stds}
    shown_ids = set(winner_ids)
    for group in confirms + others:
        for item in group["items"]:
            shown_ids.add(item["id"])
    lower = None
    if stopped:
        ranked = []
        pools = (
            (industries, "地方行业"),
            (generals, "地方综合"),
            (national_industries, "国家行业"),
            (national_generals, "国家综合"),
            (watersheds, "地方流域或区域"),
        )
        for pool, tier_name in pools:
            for item in pool:
                if item["id"] in stats and item["id"] not in shown_ids and item["id"] not in winner_ids:
                    brief = _brief(item, stats[item["id"]])
                    brief["tier_label"] = tier_name
                    ranked.append(brief)
                    shown_ids.add(item["id"])
        if ranked:
            shown, more = _pin_general(ranked)
            if execute["conditional"]:
                lower_text = "若最后采用「%s」的限值，下面这些同名限值不执行，也不比较数值。" % execute_tier
            else:
                lower_text = "上面这一位已经规定了%s。下面这些同名限值不执行，也不比较数值。" % resolved
            lower = {"text": lower_text, "items": shown, "more": more}

    empty = ""
    if execute is None:
        named = bool(confirms or (spelling and (spelling["higher"] or spelling["same"] or spelling["lower"])))
        if named:
            empty = "上面这些标准写了这个项目，但还没有指定适用哪一份，所以这里不给出一个该执行的数。"
        else:
            empty = "已提取的标准里没有写出%s。未提取的标准里有没有，这次不能判断。" % resolved

    return {
        "ready": True,
        "error": "",
        "pollutant": resolved,
        "query": (pollutant or "").strip(),
        "medium": medium,
        "region": region,
        "notes": notes,
        "options": options,
        "gap": gap,
        "confirms": confirms,
        "misses": misses,
        "execute": execute,
        "others": others,
        "lower": lower,
        "spelling": spelling,
        "empty": empty,
    }


def _place_rank(std, region):
    if std["region"] == region and std["tier"] == "watershed":
        return 1
    if std["region"] == region and std["tier"] == "industry":
        return 2
    if std["region"] == region and std["tier"] == "general":
        return 3
    if std["region"] == "全国" and std["tier"] == "industry":
        return 4
    if std["region"] == "全国" and std["tier"] == "general":
        return 5
    return 9


def _spelling(conn, pollutant, pool, region, winner_rank, medium=""):
    other = SPELLING.get(pollutant)
    if not other:
        return None
    stats = _stats_for(conn, other, medium)
    higher, same, lower = [], [], []
    for std in pool:
        stat = stats.get(std["id"])
        if not stat:
            continue
        brief = _brief(std, stat)
        brief["written"] = other
        rank = _place_rank(std, region)
        if winner_rank is None or rank < winner_rank:
            higher.append(brief)
        elif rank == winner_rank:
            same.append(brief)
        else:
            lower.append(brief)
    if not higher and not same and not lower:
        return None
    return {
        "other": other,
        "higher": higher[:CONFIRM_SHOW],
        "same": same[:CONFIRM_SHOW],
        "lower": lower[:LOWER_EXTRA],
    }


def _blank(error, notes):
    return {
        "ready": False,
        "error": error,
        "pollutant": "",
        "query": "",
        "medium": "",
        "region": "",
        "notes": notes,
        "options": {"watersheds": [], "industries": [], "nationals": []},
        "gap": None,
        "confirms": [],
        "misses": [],
        "execute": None,
        "others": [],
        "lower": None,
        "spelling": None,
        "empty": "",
    }
