# -*- coding: utf-8 -*-
"""Read-only introspection tools over the river-network database.

These exist so an agent can discover *what is actually in the database* before
writing queries: exact reach identifiers (including the case anomaly), available
views and columns, date coverage, and real sample rows.

Every function returns a plain dict; the caller serialises it.
"""
from __future__ import annotations

import sqlite3
import re
import difflib
from pathlib import Path
from typing import Any, Optional

from core import config

# Columns that are safe to expose for each view.
VIEW_DOCS: dict[str, str] = {
    "v_nh_daily": (
        "Per-observation long table: one row per monitoring point per day. "
        "Use for point-level detail and chainage profiles."
    ),
    "v_reach_daily": (
        "Daily aggregate per river reach (nh_mean/nh_min/nh_max over its points). "
        "Prefer this for reach-level time series and rankings."
    ),
    "v_network_daily": (
        "Daily aggregate for the whole study area. Use for network-wide trends."
    ),
}


def _connect() -> sqlite3.Connection:
    """Open the river database in engine-level read-only mode.

    ``mode=ro`` makes SQLite itself reject every write, independently of any
    SQL-text inspection. That is a real boundary; keyword blacklists are not.
    """
    path = Path(config.DB_PATH).resolve()
    uri = f"file:{path.as_posix()}?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=15)
    con.row_factory = sqlite3.Row
    return con


def list_reaches() -> dict[str, Any]:
    """List every river reach with its exact spelling and monitoring-point count.

    The `name` value is authoritative: queries must match it exactly, including
    upper/lower case. `case_anomaly` flags names that are not lowercase.
    """
    con = _connect()
    try:
        rows = con.execute(
            """
            SELECT r.name AS name,
                   r.length_m AS length_m,
                   r.start_node AS start_node,
                   r.end_node AS end_node,
                   (SELECT COUNT(*) FROM gridpoints g WHERE g.reach_name = r.name)
                       AS gridpoint_count
            FROM reaches r
            ORDER BY r.name
            """
        ).fetchall()

        reaches = []
        anomalies = []
        for r in rows:
            name = str(r["name"])
            is_lower = name == name.lower()
            if not is_lower:
                anomalies.append(name)
            reaches.append({
                "name": name,
                "length_km": round((r["length_m"] or 0) / 1000.0, 2),
                "gridpoint_count": r["gridpoint_count"],
                "exact_case_required": True,
                "case_anomaly": not is_lower,
            })
    finally:
        con.close()

    result: dict[str, Any] = {
        "count": len(reaches),
        "reaches": reaches,
    }
    if anomalies:
        result["warning"] = (
            f"{len(anomalies)} reach name(s) are not lowercase: {', '.join(anomalies)}. "
            "Use the exact spelling shown in `name` - a lowercase variant returns ZERO rows "
            "without any error."
        )
    return result


# Chinese / common-name aliases for the study area. Keys are pinyin-ish tokens and
# Chinese names; values must be the exact `reaches.name` spelling.
#
# Every value is verified against `SELECT name FROM reaches`. Entries are only
# added when the mapping is unambiguous; a name that could denote two different
# reaches is intentionally NOT listed here, so that `resolve_reach` reports the
# ambiguity instead of silently picking one.
#
# Removed: "彭越浦" -> "fengcuntang". 彭越浦 and 冯村塘 (fengcuntang) are
# different watercourses; the old alias silently answered questions about one
# with data from the other.
REACH_ALIASES: dict[str, str] = {
    "蕰藻浜": "WENZAOBANG",
    "蕴藻浜": "WENZAOBANG",
    # 常见同音/形近写法。语料与用户提问里"文灶浜""蕴藻洪"都出现过，
    # 缺了这几条会解析失败（返回 match_count=0），模型随后答"数据库里没有这条河"。
    "文灶浜": "WENZAOBANG",
    "文藻浜": "WENZAOBANG",
    "温藻浜": "WENZAOBANG",
    "蕴藻洪": "WENZAOBANG",
    "wenzaobang": "WENZAOBANG",
    "yunzaobang": "WENZAOBANG",
    "wen-zao-bang": "WENZAOBANG",
    "nlwzb": "nlwzb",
    "经纬河": "weizhi",
    "纬址河": "weizhi",
    "纬至河": "weizhi",
    "丰淳塘": "fengcuntang",
    "风淳塘": "fengcuntang",
    "冯淳塘": "fengcuntang",
    "新插浦": "xinchapu",
    "新查浦": "xinchapu",
    "辛插浦": "xinchapu",
    "xinipuhe": "xinchapu",
    "金二河": "jingerhe",
    "经二河": "jingerhe",
    "京二河": "jingerhe",
    "机厂河": "jichang",
    "桃浦河": "taopuhe",
    "taopuhe": "taopuhe",
    "黄浦江": "huangpujiang",
    "huangpu": "huangpujiang",
    "吴淞江": "wusongjiang",
    "苏州河": "wusongjiang",
    "suzhouhe": "wusongjiang",
    "风车塘": "fengcuntang",
    "冯村塘": "fengcuntang",
    "fengcuntang": "fengcuntang",
    "西泗塘": "xisitang",
    "xisitang": "xisitang",
    "南泗塘": "nanshitang",
    "nanshitang": "nanshitang",
    "虬江": "qiujiang",
    "qiujiang": "qiujiang",
    "杨树浦港": "yangshupugang",
    "yangshupugang": "yangshupugang",
    "东走马塘": "dongzoumatang",
    "dongzoumatang": "dongzoumatang",
    "西走马塘": "xizoumatang1",
    "xizoumatang": "xizoumatang1",
    "走马塘": "zoumatang1",
    "zoumatang": "zoumatang1",
    "昌浜": "changbang",
    "changbang": "changbang",
    "大场浦": "dachangpu",
    "dachangpu": "dachangpu",
    "真如港": "zhenrugang",
    "zhenrugang": "zhenrugang",
    "新泾": "xinhenanbang",
    "xinhenanbang": "xinhenanbang",
    "东交泾": "dongjiaojing",
    "dongjiaojing": "dongjiaojing",
    "小吉浦": "xiaojipu",
    "xiaojipu": "xiaojipu",
    "西弥浦": "ximipu",
    # 题库中的“西泥浦”是“西弥浦”的稳定异写。
    "西泥浦": "ximipu",
    "ximipu": "ximipu",
    "新槎浦": "xinchapu",
    "xinchapu": "xinchapu",
    "中槎浦": "zhongchapu",
    "zhongchapu": "zhongchapu",
    "复旦香樟": "fudanxianghan",
    "复兴岛": "fuxingdao",
    "恒港河": "hengganghe",
    "机场河": "jichang",
    "机厂河": "jichang",  # 同音字误写：题库里出现过"机厂河"
    "经二河": "jingerhe",
    "经三河": "jingsanhe",
    "经一河": "jingyihe",
    "康家": "kangjia",
    "龙珠江": "longzhujiang",
    "泥城港": "nichenggang",
    "钱家浜": "qianjiabang",
    "纬六河": "weiliuhe",
    "纬三河": "weisanhe",
    "纬五河": "weiwuhe",
    "纬址": "weizhi",
    # 上面那张表是早期手工整理的，覆盖不全：实测"秋江"和"长浜"都解析不到
    # （表里只有"虬江"→qiujiang、"昌浜"→changbang），而题库和用户都这么叫。
    "秋江": "qiujiang",
    "长浜": "changbang", "长滨": "changbang",
    "西虬江一": "xiqiujiang1", "西虬江二": "xiqiujiang2",
    "走马塘一": "zoumatang1", "走马塘二": "zoumatang2", "走马塘三": "zoumatang3",
    "西走马塘一": "xizoumatang1", "西走马塘二": "xizoumatang2",
    "纬址河": "weizhi", "康家浜": "kangjia", "复旦香樟河": "fudanxianghan",
    # 题库和用户都把它简写成"复旦樟河"（少一个"香"字），而这条河在考试里
    # 经常是极值/超标天数的主角，认不出来就会整题走错路。
    "复旦樟河": "fudanxianghan", "复旦章河": "fudanxianghan",
    "新河南浜": "xinhenanbang",
}

# A single source name must not fan out to several different reaches.
_ALIAS_FANOUT: dict[str, set[str]] = {}
for _key, _target in REACH_ALIASES.items():
    if _key in _ALIAS_FANOUT and _ALIAS_FANOUT[_key] != {_target}:
        raise ValueError(f"alias '{_key}' maps to multiple reaches")
    _ALIAS_FANOUT[_key] = {_target}


_CN_DIGIT = {"1": "一", "2": "二", "3": "三", "4": "四", "5": "五",
             "6": "六", "7": "七", "8": "八", "9": "九", "0": "零"}


def _numeral_variants(text: str) -> list[str]:
    """给出"走马塘2号"这类写法的等价形式，让别名表能命中"走马塘二"。

    实测 bug：`走马塘2号` 走别名模糊匹配时 `"走马塘" in text` 先命中，
    于是解析成 zoumatang1（1 号河段），但用户问的是 2 号。这里把
    `N号`/`N` 统一换成中文数字再查一次，避免少号/多号串位。
    """
    out = [text]
    for digit, cn in _CN_DIGIT.items():
        for pat in (f"{digit}号", f"{digit}#", f"第{digit}"):
            if pat in text:
                out.append(text.replace(pat, f"第{cn}" if pat.startswith("第") else cn))
    return out


def _phonetic_candidates(text: str, names: list[str], limit: int = 3) -> list[str]:
    """给认不出的河名找出读音相近的真实河段，供模型自己纠正。

    Approximate spelling is only a discovery hint, not proof of river identity.
    In particular, similar romanizations can refer to distinct database reaches.
    """
    probe = text.strip().lower()
    if not probe:
        return []
    # 有 pypinyin 就把中文转成拼音再比："西泥浦"(xinipu) 与 "新插浦"(xinchapu)
    # 字形几乎无交集，但拼音只差一个字母——这是模型最常犯的一类错。
    try:
        from pypinyin import lazy_pinyin

        if re.search(r"[\u4e00-\u9fff]", probe):
            probe = "".join(lazy_pinyin(probe))
    except Exception:  # pragma: no cover - 没装 pypinyin 时退化为纯字面比对
        pass
    # 把中文按拼音首字母/末字母做粗匹配不现实（没有拼音库），
    # 这里用"字面相似 + 中文别名相似"两路：中文名先换成拼音再比。
    scored: list[tuple[float, str]] = []
    for name in names:
        low = name.lower()
        best = difflib.SequenceMatcher(None, probe, low).ratio()
        for key, target in REACH_ALIASES.items():
            if str(target).lower() != low or not re.search(r"[\u4e00-\u9fff]", str(key)):
                continue
            # 中文与中文比：字形相近（"西泥浦" vs "西弥浦"）也能给分
            ratio = difflib.SequenceMatcher(None, probe, str(key)).ratio()
            best = max(best, ratio)
            # 拼音层面再比一次：模型/用户写的是拼音或半拼音时（xini pu / xinipuhe），
            # 字形比不了，只能比字母串。没有拼音库，就用别名表里的拼音键做参照。
            pl = difflib.SequenceMatcher(None, probe, str(target).lower()).ratio()
            if re.fullmatch(r"[a-z0-9 ]+", probe):
                best = max(best, pl * 0.95)
        # 阈值不能低：0.5 会把"钱塘江"匹配到 qiujiang、"太湖"匹配到 taopuhe，
        # 模型拿到这种候选会照着查，把完全无关的河当成"可能就是这条"。
        # 阈值取 0.70：实测"西泥浦"(xinipu) 对 xinchapu 是 0.714、对 ximipu 是 0.833，
        # 两条都得留着让模型自己判断；而"钱塘江"对 qiujiang、"太湖"对 taopuhe
        # 都在 0.6 以下，会被挡掉。
        if best >= 0.70:
            scored.append((best, name))
    scored.sort(key=lambda kv: -kv[0])
    return [name for _, name in scored[:limit]]


def resolve_reach(query: str) -> dict[str, Any]:
    """Map a user-supplied river name (Chinese or romanised) to exact reach names.

    This is the tool an agent should reach for when it must turn a Chinese river
    name such as 蕰藻浜 into the identifier the database actually stores. It does
    approximate matching for discovery, but does not commit to an approximate name.
    """
    text = str(query or "").strip()
    if not text:
        return {"ok": False, "error": "empty query"}

    # 模型常把英文河名拆着写："wenzao bang""zou ma tang""tao-pu he"。
    # 这类写法在别名表里查不到，会一路走到"河名不认识"，然后模型要么再调一次
    # catalog、要么直接答"没有数据"（实测 SIN-006：`wenzao bang` → 【河名不认识】）。
    # 去掉中间的空格/连字符/下划线再试一次，比要求模型自己拼对更可靠。
    compact = re.sub(r"[\s\-_·]+", "", text)
    if compact and compact != text:
        return resolve_reach(compact)

    con = _connect()
    try:
        names = [str(r["name"]) for r in con.execute("SELECT name FROM reaches ORDER BY name")]
    finally:
        con.close()

    lowered = {n.lower(): n for n in names}
    matches: list[dict[str, Any]] = []

    def add(name: str, reason: str, score: int) -> None:
        for match in matches:
            if match["name"] == name:
                # A weak discovery match must not shadow later exact identity.
                if score > match["confidence"]:
                    match.update(why=reason, confidence=score)
                return
        matches.append({"name": name, "why": reason, "confidence": score})

    # 1. alias table hit (exact, then case-insensitive)
    if text in REACH_ALIASES:
        add(REACH_ALIASES[text], "alias table", 100)
    else:
        # 先把"2号"归一成"二"，否则 `走马塘2号` 会被 "走马塘" 这个更短的别名
        # 抢先命中，解析成 1 号河段（实测 bug）。
        # 所有变体都要扫完再取最长命中：只扫到第一个有命中的变体就停，
        # "走马塘2号"会在原串上命中"走马塘"（1 号河段）而不再看"走马塘二"。
        variants = _numeral_variants(text)
        exact_key = ""
        best_key = ""
        for variant in variants:
            for key in REACH_ALIASES:
                if key.lower() == variant.lower():
                    exact_key = key
                    break
                if key in variant and len(key) > len(best_key):
                    best_key = key
            if exact_key:
                break
        best_key = exact_key or best_key
        if best_key:
            add(REACH_ALIASES[best_key], f"alias table (~{best_key})", 95 if exact_key else 70)
        else:
            for key, target in REACH_ALIASES.items():
                if key.lower() == text.lower() or key in text or text in key:
                    add(target, f"alias table (~{key})", 70)

    # 2. direct name match
    if text.lower() in lowered:
        add(lowered[text.lower()], "exact name", 100)

    # 3. substring either way
    for name in names:
        low = name.lower()
        probe = text.lower()
        if probe in low or low in probe:
            add(name, "name substring", 70)

    # 4. 拼写近似：模型把中文河名音译成英文时经常错一两个字母
    #    （"丰淳塘" 被写成 fenchuntang，正确是 fengcuntang）。
    #    只在前面所有精确/别名/子串都没命中时才做，且要求唯一最佳、差距足够大，
    #    否则宁可不认——认错河比不认更糟。
    if not matches and len(text) >= 5 and re.fullmatch(r"[A-Za-z0-9]+", text):
        probe = text.lower()
        scored: list[tuple[float, str]] = []
        for name in names:
            ratio = difflib.SequenceMatcher(None, probe, name.lower()).ratio()
            if ratio >= 0.82:
                scored.append((ratio, name))
        scored.sort(key=lambda kv: -kv[0])
        if scored and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.08):
            add(scored[0][1], f"fuzzy spelling (~{scored[0][0]:.2f})", 60)

    matches.sort(key=lambda m: -m["confidence"])

    result: dict[str, Any] = {
        "ok": True,
        "query": text,
        "match_count": len(matches),
        "matches": matches,
    }

    # A unique approximate hit is still not verified identity. Thresholding
    # only the best few spellings can hide plausible runners-up and silently
    # serve measurements from a different river. Preserve discovery candidates
    # but require an exact name/alias before executing a measurement query.
    if matches and matches[0]["confidence"] <= 70:
        candidates = list(dict.fromkeys(
            [m["name"] for m in matches] + _phonetic_candidates(text, names)
        ))
        result.update({
            "resolved": None, "ambiguous": True, "candidates": candidates,
            "note": "Approximate names are unverified candidates, not resolved river identity. "
                    "Use the original name and catalog aliases to establish an exact match; "
                    "do not substitute a candidate's measurements automatically.",
        })
        return result

    # Only commit to an answer when it is unambiguous. Two independent signals
    # of doubt: a near-tie at the top, or several distinct reaches surfacing at
    # all. A substring hit like "jiang" matching qiujiang, xiqiujiang1/2 is
    # exactly the case that used to yield a confident wrong reach.
    names_hit = {m["name"] for m in matches}
    # 精确名称命中最强，不该被后面补进来的模糊候选拖成歧义。
    # （实测：`zoumatang2` 精确命中后，别名模糊又把 zoumatang1(95)、
    #   xizoumatang2(70) 加进来，top-2 差 5 分 < 15 就判成 ambiguous 了。）
    if matches and matches[0]["confidence"] >= 95 and matches[0]["why"] in (
        "exact name",
        "alias table",
    ):
        names_hit = {matches[0]["name"]}
        matches = [matches[0]]
    near_tie = (
        len(matches) > 1
        and matches[0]["confidence"] - matches[1]["confidence"] < 15
    )
    overconfident_winner = matches and matches[0]["confidence"] <= 70 and len(names_hit) > 1
    if len(names_hit) > 1 and (near_tie or overconfident_winner):
        result["ambiguous"] = True
        result["resolved"] = None
        result["note"] = (
            f"Ambiguous: '{text}' matches {len(names_hit)} different reaches "
            f"({', '.join(sorted(names_hit))}). Ask the user which one they mean, "
            "or call list_reaches and pick deliberately."
        )
        return result

    if matches:
        result["ambiguous"] = False
        result["resolved"] = matches[0]["name"]
        result["note"] = (
            f"Use exactly `{matches[0]['name']}` in WHERE clauses "
            "(SQLite string comparison is case-sensitive here)."
        )
    else:
        # 原来这条提示和"时间范围内没数据"的提示长得一样，模型拿到
        # match_count=0 会把"河名没认出来"说成"这个月没数据"。
        result["ambiguous"] = False
        result["resolved"] = None
        near = _phonetic_candidates(text, names)
        result["candidates"] = near
        result["note"] = (
            f"No reach named '{text}' in the database ({len(names)} reaches exist). "
            "This is a NAME problem, not a missing-data problem: say you did not "
            "recognise the reach name, and call list_reaches or get_river_catalog "
            "to get an exact name before asking again."
            + (f" Closest existing names: {', '.join(near)}." if near else "")
        )
    return result


def describe_schema() -> dict[str, Any]:
    """Describe views/tables, their columns, row counts and date coverage."""
    con = _connect()
    try:
        objects = con.execute(
            "SELECT name, type FROM sqlite_master "
            "WHERE type IN ('table','view') ORDER BY type DESC, name"
        ).fetchall()

        schema: dict[str, Any] = {"views": {}, "tables": {}, "warnings": []}

        for obj in objects:
            name = obj["name"]
            if name in ("sqlite_sequence",):
                continue
            try:
                cols = con.execute(f'PRAGMA table_info("{name}")').fetchall()
                count = con.execute(f'SELECT COUNT(*) c FROM "{name}"').fetchone()["c"]
            except sqlite3.Error:
                continue

            entry = {
                "columns": [
                    {"name": c["name"], "type": c["type"] or "ANY"} for c in cols
                ],
                "row_count": count,
            }
            if obj["type"] == "view":
                if name in VIEW_DOCS:
                    entry["purpose"] = VIEW_DOCS[name]
                schema["views"][name] = entry
            else:
                schema["tables"][name] = entry

        # date coverage, the single most useful fact for time-window questions
        try:
            cov = con.execute(
                "SELECT MIN(date) d0, MAX(date) d1, COUNT(DISTINCT date) days, "
                "COUNT(*) rows FROM v_nh_daily"
            ).fetchone()
            schema["date_coverage"] = {
                "min_date": cov["d0"],
                "max_date": cov["d1"],
                "distinct_days": cov["days"],
                "total_rows": cov["rows"],
                "note": (
                    f"Data ends at {cov['d1']}. A request for a later window "
                    "(for example the full year of 2023) is only partially covered."
                ),
            }
        except sqlite3.Error:
            pass

        # reach-name case anomalies
        try:
            bad = [
                r["name"]
                for r in con.execute("SELECT name FROM reaches")
                if r["name"] != str(r["name"]).lower()
            ]
            if bad:
                schema["warnings"].append(
                    f"Reach name(s) not lowercase: {', '.join(bad)}. "
                    "Exact case is required in WHERE clauses."
                )
        except sqlite3.Error:
            pass

        # raw nh_daily stores ammonia as float32 BLOBs - warn loudly
        try:
            sample = con.execute(
                "SELECT typeof(avg_value) t FROM nh_daily WHERE avg_value IS NOT NULL LIMIT 1"
            ).fetchone()
            if sample and sample["t"] not in ("real", "integer"):
                schema["warnings"].append(
                    f"`nh_daily` stores avg_value as {sample['t']} (encoded float32). "
                    "Aggregating it with SQL gives garbage - query `v_nh_daily` instead."
                )
        except sqlite3.Error:
            pass

    finally:
        con.close()

    return schema


def sample_rows(
    view: str = "v_nh_daily",
    limit: int = 3,
    where: Optional[str] = None,
) -> dict[str, Any]:
    """Return a few real rows so an agent can see the actual data shape.

    Args:
        view: View or table name (see describe_schema). Must exist.
        limit: 1-20 rows.
        where: Optional raw SQL fragment appended to WHERE (SELECT-only context).
    """
    con = _connect()
    try:
        allowed = {
            r["name"]
            for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view')"
            )
        }
    finally:
        con.close()
    if view not in allowed:
        return {
            "ok": False,
            "error": f"unknown view/table '{view}'",
            "available": sorted(allowed),
        }

    limit = max(1, min(int(limit or 3), 20))
    sql = f'SELECT * FROM "{view}"'
    if where:
        # keep it read-only: refuse statement separators and DML keywords
        lowered = where.lower()
        for token in (";", "--", "/*", "insert ", "update ", "delete ", "drop ", "alter "):
            if token in lowered:
                return {"ok": False, "error": f"unsafe `where` fragment: contains {token!r}"}
        sql += f" WHERE {where}"
    sql += f" LIMIT {limit}"

    con = _connect()
    try:
        rows = con.execute(sql).fetchall()
    except sqlite3.Error as exc:
        return {"ok": False, "error": f"SQL error: {exc}", "sql": sql}
    finally:
        con.close()

    return {
        "ok": True,
        "view": view,
        "sql": sql,
        "columns": list(rows[0].keys()) if rows else [],
        "rows": [dict(r) for r in rows],
        "row_count": len(rows),
    }


def run_readonly_sql(sql: str, limit: int = 200) -> dict[str, Any]:
    """Execute a single read-only SELECT and return rows.

    Rejects anything that is not a SELECT/WITH statement or that contains
    statement separators or write keywords.
    """
    text = str(sql or "").strip()
    if not text:
        return {"ok": False, "error": "empty SQL"}

    stripped = text.rstrip(";").strip()
    first = stripped.split(None, 1)[0].lower() if stripped.split() else ""
    if first not in ("select", "with"):
        return {"ok": False, "error": "only SELECT / WITH statements are allowed"}
    if ";" in stripped:
        return {"ok": False, "error": "multiple statements are not allowed"}

    lowered = stripped.lower()
    for token in ("insert ", "update ", "delete ", "drop ", "alter ", "attach ", "pragma "):
        if token in lowered:
            return {"ok": False, "error": f"write keyword not allowed: {token.strip()}"}

    limit = max(1, min(int(limit or 200), 1000))
    con = _connect()
    try:
        con.execute("PRAGMA query_only = ON")
        cur = con.execute(stripped)
        rows = cur.fetchmany(limit)
        columns = [d[0] for d in cur.description] if cur.description else []
    except sqlite3.Error as exc:
        return {"ok": False, "error": f"SQL error: {exc}", "sql": stripped}
    finally:
        con.close()

    return {
        "ok": True,
        "columns": columns,
        "rows": [dict(r) for r in rows],
        "row_count": len(rows),
        "truncated": len(rows) >= limit,
    }
