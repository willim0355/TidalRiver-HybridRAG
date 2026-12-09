# -*- coding: utf-8 -*-
"""Question planner for document, river-data, hybrid and clarification routes.

路由的核心原则：**按问题在问什么类型的信息来判定，而不是看出现了哪些词**。

- 问「为什么/机理/阶段/治理/政策/方法」      → 文档检索（即使句子里有河名）
- 问「连通/相连/起止/全长/上下游/拓扑」      → 河网目录（get_river_catalog）
- 问「数值/趋势/排名/对比」且带具体河段名    → 河网数值工具
- 以上都不明确                              → 文档检索兜底

旧实现只用 RIVER_HINTS 做子串包含判断，导致「苏州河…分了几个阶段」被判成河网查询，
而「恒港河通到大场浦吗」又因为没命中完整河段名而被判成文档查询。
"""
from __future__ import annotations

import json
import re
from typing import Any

from core import config
from river import river_service


# --- 意图信号（按信息类型分类，不按实体分类） ---
RIVER_VALUE_SIGNALS = (
    "多少", "浓度", "数值", "最高", "最低", "均值", "平均", "日均", "月均", "年均",
    "排名", "排序", "前几", "前10", "前五", "前三条", "最差", "最好", "最脏", "最干净",
    "趋势", "走势", "变化", "波动", "范围", "对比", "相比", "差多少", "相差", "差点",
    "升还是降", "降下来", "降了", "降吗", "一直在降", "反弹", "回升", "回落",
    "mg/l", "mg／l", "超标", "达标情况", "哪个月", "哪一年", "哪年",
    "情况如何", "什么情况", "最近", "近况",
)
# 结构类：只保留真正问拓扑/几何关系的说法。
# 注意不要放 "上下游"/"哪几条河"——前者常出现在水质描述里，后者常出现在排名题里。
RIVER_STRUCT_SIGNALS = (
    "连通", "相连", "连到", "通到", "接哪", "相接", "接上", "起止", "起点", "终点",
    "两头", "全长", "长度", "多少公里", "多少米", "拓扑", "相邻", "汇入",
    "河网图", "画图", "是啥关系", "什么关系", "结构关系",
)
# 月份/日期这类“局部时间词”，不能当成“河名/实体”
_MONTH_PATTERNS = re.compile(r"[0-9一二三四五六七八九十]{1,2}\s*月|[0-9]{1,2}\s*号")
DOC_SIGNALS = (
    "为什么", "为何", "原因", "机理", "原理", "机制", "怎么治", "如何治理", "治理办法",
    "方法", "手段", "技术", "标准", "政策", "规划", "文件", "文献", "论文", "研究",
    "结论", "依据", "定义", "是什么", "什么叫", "阶段", "分期", "划分", "历史",
    "发展", "经验", "启示", "评价体系", "指标选取",
    # 表格类：问"指标/项目/断面/年份"的题几乎都要翻表，而表只在文献里。
    # 不加这条时「这五个指标里，哪一个是从1989年才开始监测的？」会被判成
    # 无文档意图 → 不催工具 → 模型反问"哪五个指标"就结束了（v3 冒烟实测）。
    "指标", "项目", "断面", "年份",
)
# 模型在反问用户"你说的 X 是指什么"时，X 本来应该由它自己去文献里查。
_DEFER_REF_RE = re.compile(
    r"(指(?:的)?(?:是)?哪些|是哪几个|具体指|指的是什么|没有(?:明确)?(?:说明|指出)|"
    r"你说的|您说的|问题中(?:没有|未))"
)


def _is_deferral(question: str, answer: str) -> bool:
    """答案是不是在把"X 是什么"反问回给用户。

    只对没有拿到任何证据的轮次判断：模型手里有检索结果时反问属于正常澄清，
    没结果时反问基本等于"我没查就直接问你了"。
    """
    text = (answer or "").strip()
    if not text or len(text) > 400:
        return False
    # 只有出现了问号或"请补充/请您"才算反问，避免把正式答案里的
    # "本研究采用的是…指标"之类的表述误判。
    if "？" not in text and "?" not in text and "请补充" not in text and "请您" not in text:
        return False
    return bool(_DEFER_REF_RE.search(text))


# 只有出现这些词，才说明用户真的想要“河网模型里的数值”
RIVER_SCOPE_SIGNALS = ("河网", "全网", "nh", "氨氮", "河段", "测点", "监测点", "桩号", "节点")


# 这些名字虽然与库里某条河等价，但在题里出现时多半是在讲**文献对象**，
# 而不是在向数据库要数：苏州河=吴淞江，可问到"苏州河 1986—2020 分几个阶段"
# 时数据库里根本没有那段历史。所以它们只在同时出现"数据库口径"（"数据库/河网/
# 全网/mg/L"…）或具体日期时才被当成河网实体。
_DOC_LEAN_NAMES = {"苏州河", "吴淞江", "苏州"}


def _match_reach(question: str) -> list[str]:
    """在问题里找出显式提到的河段名（支持中文名与英文 id）。

    `_DOC_LEAN_NAMES` 里的名字需要"数据库口径"佐证才计入，否则
    「2015年苏州河的氨氮浓度是多少」会被当成河网数值题，模型于是回答
    "数据库覆盖 2021-01-02 至 2023-12-01，2015 年不在范围内"——
    而这道题问的其实是文献（v3_full4 DOC-STD-017 实测）。
    """
    text = question.lower()
    matched: list[str] = []
    try:
        reaches = river_service.catalog().get("reaches", []) or []
    except Exception:
        reaches = []
    for name in reaches:
        if not name:
            continue
        if str(name).lower() in text:
            matched.append(str(name))
    # 中文常用名补充：目录里存的是拼音，用户常用汉字名
    for zh, pinyin in _ZH_ALIASES.items():
        if zh not in question:
            continue
        if zh in _DOC_LEAN_NAMES and not _RIVER_DATA_HINT_RE.search(question):
            continue
        if pinyin not in matched:
            matched.append(pinyin)
    return matched


# 「数据库口径」佐证：只有这类词出现时，"苏州河"才真的是向库要数。
_RIVER_DATA_HINT_RE = re.compile(
    r"(数据库|数据里|库里|河网|全网|测点|监测点|网格点|桩号|节点里|"
    r"mg\s*/\s*L|月均|年均|日均|排名|排名前三)",
    re.IGNORECASE,
)


# 中文河名 ↔ 目录拼音（只补常见几条，其余靠模型判断）
_ZH_ALIASES = {
    "经纬河": "weizhi",
    "纬址河": "weizhi",
    # 题库里把"复旦香樟河"写成"复旦樟河"，路由认不出就当成了"没说清查哪条河"，
    # 于是回一句"请指定范围"。DIST-010/012 这类"三年/全年极值"题都栽在这。
    "复旦香樟河": "fudanxianghan",
    "复旦樟河": "fudanxianghan",
    "复旦章河": "fudanxianghan",
    "新插浦": "xinchapu",
    "丰淳塘": "fengcuntang",
    "金二河": "jingerhe",
    "机厂河": "jichang",
    "桃浦河": "taopuhe",
    "蕴藻浜": "WENZAOBANG",
    "蕰藻浜": "WENZAOBANG",
    "蕴南浜": "WENZAOBANG",
    "文灶浜": "WENZAOBANG",
    "文藻浜": "WENZAOBANG",
    "温藻浜": "WENZAOBANG",
    "黄浦江": "huangpujiang",
    "吴淞江": "wusongjiang",
    "苏州河": "wusongjiang",
    "长浜": "changbang",
    "秋江": "qiujiang",
    "恒港河": "hengganghe",
    "大场浦": "dachangpu",
    "西泗塘": "xisitang",
    "南泗塘": "nanshitang",
    "走马塘": "zoumatang1",
    "新槎浦": "xinchapu",
    "真如港": "zhenrugang",
}


def _extract_json(text: str) -> dict[str, Any] | None:
    match = re.search(r"\{[\s\S]*\}", text or "")
    if not match:
        return None
    try:
        value = json.loads(match.group(0))
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        return None


_DOC_SCOPE_RE = re.compile(
    r"(文献|论文|研究|报告|标准|规划|指南|文件|政策|阶段|章节|表\s*\d|图\s*\d|"
    r"提出了|认为|指出|结论|机理|原理|方法|经验|启示)"
)
_RIVER_SCOPE_RE = re.compile(
    r"(数据库|数据里|河网|全网|测点|监测点|网格点|桩号|节点里|"
    r"氨氮|nh3|nh-n|mg/l|年均|月均|日均)"
)
# 单点数值题的说法：问的是"某时某地的一个数"，不是文献结论。
# 排名/最高最低/趋势这类词既可能是文献结论（"下降趋势"）也可能是数据库查询
# （"排名前三"），单独出现不足以判成混合题。
_POINT_VALUE_RE = re.compile(
    r"(是多少|多少mg|浓度是|数值是|月均|年均|日均|平均值|平均是|"
    r"最高的是|排名|前三|前五|那几天|当天|那天)"
)
_RIVER_NAME_HINT_RE = re.compile(r"(河|浜|塘|泾|浦|江|港)")


def _looks_mixed(q: str, reaches: list[str]) -> bool:
    """是不是"文献 + 数据库"的混合题。

    判据（满足任一）：
      1) 同时出现文献口径词与数据库口径词（"文献说…那数据库里…"）；
      2) 出现河段名 + 明确的数值询问词（是不是/多少/月均/排名…）。

    只靠 DOC_SIGNALS 的优先级判断会把混合题整题压成文档题，
    模型于是只检索文献、不碰数据库（v3 冒烟 MIX-001 实测）。
    反过来，判得太宽会把「苏州河这些年水质变化分几个阶段？最后阶段跟前面对比咋样？」
    也判成混合题——那句里的"对比"是文献里的分段对比，不是数据库查询。
    """
    has_doc_scope = bool(_DOC_SCOPE_RE.search(q))
    has_river_scope = bool(_RIVER_SCOPE_RE.search(q.lower()))
    if has_doc_scope and has_river_scope:
        return True
    if reaches and _POINT_VALUE_RE.search(q):
        return has_doc_scope
    return False


def _fallback(question: str) -> dict[str, Any]:
    q = question or ""
    lower = q.lower()
    # 具体到某一天/某个月的写法（"2021年11月11日""2022-05""2023年9月"）：
    # 河网数据库是按日存的，这种问法几乎一定是在问本库的数值。
    _RIVER_DATE_RE = re.compile(
        r"(\d{4}\s*[-年/.]\s*\d{1,2}\s*[-月/.]\s*\d{1,2}|\d{4}\s*[-年/.]\s*\d{1,2}\s*月)"
    )

    wants_value = any(sig in lower for sig in RIVER_VALUE_SIGNALS)
    wants_struct = any(sig in lower for sig in RIVER_STRUCT_SIGNALS)
    wants_doc = any(sig in q for sig in DOC_SIGNALS)
    has_scope = any(sig in lower for sig in RIVER_SCOPE_SIGNALS)
    # 空间范围：明确到河段/测点/整网，或问“哪几条河”（整网排名）。
    # 只说“氨氮”不算限定了范围，否则“最近的氨氮情况”会被误当成有范围。
    has_spatial_scope = bool(
        re.search(r"哪几条?河|哪些河|河网|全网|河段|测点|监测点|桩号|节点", q)
    )
    reaches = _match_reach(q)
    # 提到具体河段名，同样算“有实体”——用户已经限定了范围。
    # 注意：`has_scope`（氨氮/mg/L/浓度这类"指标词"）**不单独**构成实体。
    # 反例（2026-11-11 v3_full4 实测）：「2015年苏州河的氨氮和总磷浓度是多少？」
    # 因"氨氮"命中 RIVER_SCOPE_SIGNALS 而被判成河网数值题，模型于是回答
    # "数据库覆盖 2021-01-02 至 2023-12-01，2015 年不在范围内"——
    # 这道题问的是文献里的历史水质，不是本库。指标词只有在同时出现
    # 空间范围（河段/测点/河网/全网）或具体河名时才算数。
    has_entity = bool(reaches) or has_spatial_scope

    # “上下游一起降”是在问水质改善是否同步，属于文献结论，不是拓扑查询
    downstream_doc = ("上下游" in q) and any(k in q for k in ("降", "变化", "好", "差", "改善"))

    # 指标词（氨氮/mg/L/浓度）+ 数值询问词，但句子里**没有任何**河名：
    # 这是"想查库但没说查哪条河"的澄清场景（RIV-CLAR-001「给我看看最近的
    # 氨氮情况」）。它既不是文献题，也不该被 has_entity 的收紧规则吃掉，
    # 所以单独放一个标记，交给下面第 5 步要求澄清。
    metric_only = bool(has_scope and wants_value and not reaches and not has_spatial_scope)
    if downstream_doc:
        wants_struct = False
        wants_doc = True

    # --- 判定顺序：文档意图 > 结构意图 > 数值意图 > 混合意图 ---
    # 0) 混合意图优先：同时带文献口径（"文献说…""第三阶段…"）和数据库口径
    #    （"数据库里…""河网…"），或同时提到河段名和数值词。
    #    不加这一步时「文献说…第三阶段氨氮降了91%，那数据库里桃浦河2022年氨氮年均是多少？」
    #    会被 DOC_SIGNALS 里的"文献"直接判成纯文档题，河网工具一次都不调（v3 冒烟实测）。
    # 0c) 问"哪条河段/哪个测点最高最低"这类**榜单**问题：答案只能来自库里的
    #     统计结果，文献里没有。反例（2026-11-11）：「想找年内起落最大的那条
    #     河段，2023年按最大最小值之差算，是哪条？」因为"哪条"落在 DOC_SIGNALS
    #     里被判成文献题，模型一次河网工具都没调。
    _RANK_Q_RE = re.compile(
        r"(哪条|哪个|哪一条|哪一段).{0,8}(河|河段|测点|网格点|断面)"
        r"|(最[高低大小]|极差|最大最小值之差|起落最大).{0,12}(河段|哪条|是哪)"
        r"|(排名|排在第|排第|前[三五]|前三|前五).{0,10}(河|河段|测点)"
        r"|(全部|所有|全网|整个河网).{0,10}(河段|均值|平均)",
        re.IGNORECASE,
    )
    rank_query = bool(_RANK_Q_RE.search(q)) and not downstream_doc
    # 带文献口吻（"文献里说""论文指出"）时不算榜单题——那是在问文献结论。
    if rank_query and any(w in q for w in ("文献", "论文", "研究指出", "报告指出", "标准规定")):
        rank_query = False
    # 榜单题必须真的在问"哪一条 / 排名 / 全量统计"；只出现"最高""极差"这类
    # 修饰词不够——DIST-006「中位数和90分位大概是多少」、DIST-010「有多少天
    # 超过 2.0」都被这条正则误伤，被判成榜单题后路由改写成了文献题。
    if rank_query and not re.search(
        r"哪条|哪个|哪一条|哪一段|排名|前[三五]|全部|所有|全网|整个河网", q
    ):
        rank_query = False
    if rank_query:
        wants_doc = False
        wants_value = True

    mixed = _looks_mixed(q, reaches) if not downstream_doc else False
    # 0b) 点名了本库河段 + 要具体数值/日期：河网才是正确入口。
    #     反例（2026-11-10 实测）：「文灶浜在2021年11月11日这天的氨氮监测结果如何？」
    #     因为句里有"结果"勾中 DOC_SIGNALS，被判成纯文档题，模型于是去文献里
    #     比对"文灶浜"这个地名，回了"未检索到名为文灶浜的水体记录"，
    #     而河网数据库里这条河当天就有值（0.211 mg/L）。
    if (not downstream_doc and not mixed and reaches and _RIVER_DATE_RE.search(q)):
        needs_documents, needs_river, graph_query = False, True, False
    elif mixed:
        needs_documents, needs_river, graph_query = True, True, False
    # 1) 明确的解释性/文献性提问，一律走文档
    elif wants_doc and not downstream_doc:
        needs_documents, needs_river, graph_query = True, False, False
    elif downstream_doc:
        needs_documents, needs_river, graph_query = True, False, False
    # 2) 问拓扑关系 → 河网目录
    elif wants_struct and has_entity:
        needs_documents, needs_river, graph_query = False, True, True
    # 3) 问数值且明确落在河网口径 → 河网数值工具
    elif wants_value and has_entity:
        needs_documents, needs_river, graph_query = False, True, False
    # 3b) 只有指标词、没有任何河名和空间范围 → 想查库但该问清查什么
    elif metric_only:
        needs_documents, needs_river, graph_query = False, True, True
    # 4) 兜底：文档检索
    else:
        needs_documents, needs_river, graph_query = True, False, False

    # 5) 河网意图但没说空间范围（"最近的氨氮情况"）→ 先查目录再要求澄清
    clarification = ""
    if needs_river and not reaches and not has_spatial_scope:
        graph_query = True
        clarification = "请指定范围：某条河段、某个测点，还是整个河网？以及时间窗口。"

    dates = re.findall(r"20\d{2}[-年/](?:0?[1-9]|1[0-2])(?:[-月/](?:0?[1-9]|[12]\d|3[01]))?", q)
    coverage = river_service.catalog().get("date_coverage", {})
    start = coverage.get("min_date", "2021-01-02")
    end = coverage.get("max_date", "2023-12-01")
    if dates:
        raw = dates[0].replace("年", "-").replace("月", "-").replace("/", "-").rstrip("-")
        parts = raw.split("-")
        if len(parts) == 1:
            start, end = f"{parts[0]}-01-01", f"{parts[0]}-12-31"
        elif len(parts) == 2:
            month = int(parts[1])
            start = f"{parts[0]}-{month:02d}-01"
            end = f"{parts[0]}-{month:02d}-31"
        else:
            start = end = f"{int(parts[0]):04d}-{int(parts[1]):02d}-{int(parts[2]):02d}"

    mode = "network_timeseries"
    if graph_query:
        mode = "catalog"
    elif "最差" in q or "最高" in q or "排名" in q or "最脏" in q or "前几" in q:
        mode = "reach_rank"
    elif "全网" in q or "整个河网" in q:
        mode = "snapshot" if start == end else "network_timeseries"

    task: dict[str, Any] = {"mode": mode, "start": start, "end": end}
    if reaches:
        task["reach"] = reaches[0]
    if len(reaches) > 1:
        task["reaches"] = reaches

    return {
        "needs_documents": needs_documents,
        "needs_river_data": needs_river,
        "graph_query": graph_query,
        "reaches": reaches,
        "clarification_required": bool(clarification),
        "clarification": clarification,
        "document_query": q,
        "river_tasks": ([task] if needs_river else []),
        "reason": "intent fallback",
    }


def plan_question(question: str) -> dict[str, Any]:
    """Use a constrained LLM planner, with a deterministic fallback."""
    if not config.DEEPSEEK_API_KEY:
        return _fallback(question)
    catalog = river_service.catalog()
    reach_names = catalog.get("reaches", [])
    coverage = catalog.get("date_coverage", {})
    system = """You route questions for a water-environment RAG system.
Return JSON only. Decide whether document literature, structured river NH3-N data, or both are needed.
River modes: snapshot, network_timeseries, reach_timeseries, node_timeseries,
gridpoint_timeseries, reach_rank, gridpoint_rank, compare_reaches.
For each river task provide only applicable fields: mode, start, end, date, reach, node,
gridpoint_id, reaches, limit. Use exact reach identifiers from the supplied catalog.
If a river entity is ambiguous or missing, set clarification_required=true.
Do not invent dates outside data coverage."""
    user = json.dumps({
        "question": question,
        "date_coverage": coverage,
        "reach_catalog": reach_names,
        "output_schema": {
            "needs_documents": True,
            "needs_river_data": True,
            "clarification_required": False,
            "clarification": "",
            "document_query": question,
            "river_tasks": [],
            "reason": "short public planning summary",
        },
    }, ensure_ascii=False)
    try:
        from openai import OpenAI

        client = OpenAI(api_key=config.DEEPSEEK_API_KEY, base_url=config.DEEPSEEK_BASE_URL)
        response = client.chat.completions.create(
            model=config.DEEPSEEK_FAST_MODEL,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=0,
            max_tokens=1200,
        )
        parsed = _extract_json(response.choices[0].message.content or "")
        if not parsed:
            return _fallback(question)
        parsed.setdefault("needs_documents", False)
        parsed.setdefault("needs_river_data", False)
        parsed.setdefault("clarification_required", False)
        parsed.setdefault("clarification", "")
        parsed.setdefault("document_query", question)
        parsed.setdefault("river_tasks", [])
        parsed.setdefault("reason", "")
        if not parsed["needs_documents"] and not parsed["needs_river_data"] and not parsed["clarification_required"]:
            parsed["needs_documents"] = True
        return parsed
    except Exception:
        return _fallback(question)
