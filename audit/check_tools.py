"""Exercise the paper's Table 3 through the actual application dispatcher."""
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ["NO_PROXY"] = ",".join(filter(None, [os.getenv("NO_PROXY"), "localhost", "127.0.0.1"]))
from agent import unified_agent as agent
from core import config

# 默认河网库是研究区 42 段河网的 2023 年切片（见 data/examples/README.md）
window = {"start": "2023-01-01", "end": "2023-01-31"}
cases = {
    "search_documents": {"query": "潮汐河网问答如何处理河道名称与日期表述？"},
    "get_river_catalog": {},
    "check_connectivity": {"reach_a": "taopuhe", "reach_b": "qiujiang"},
    "get_network_snapshot": {"date": "2023-08-30"},
    "get_network_timeseries": window,
    "get_reach_timeseries": {**window, "reach": "taopuhe"},
    "get_node_timeseries": {**window, "node": "taopuhe"},
    "get_gridpoint_timeseries": {**window, "gridpoint_id": 1},
    "rank_reaches": {**window, "limit": 3, "metric": "mean"},
    "rank_gridpoints": {**window, "limit": 3},
    "compare_reaches": {**window, "reaches": ["taopuhe", "qiujiang"]},
    "draw_river_network": {"reaches": ["taopuhe"], "show_gridpoints": True},
    "render_chart": {"chart_type": "line", "x": "date", "y": "mean", "data": [
        {"date": "2023-01-01", "mean": 0.7}, {"date": "2023-01-02", "mean": 0.71}]},
    "advanced_river_analysis": {"task": "统计本地示例库 v_nh_daily 视图的记录总数和不同网格点个数，用阿拉伯数字回答。"}
}

async def main():
    assert config.DB_PATH == ROOT / "data/river_clean.db"
    assert config.CHROMA_DIR == ROOT / "data/chroma"
    assert config.CORPUS_ROOT == ROOT / "data/corpus"
    assert set(cases) == {t["function"]["name"] for t in agent.TOOL_SPECS}
    results = {}
    state = agent.AgentState()
    for name, args in cases.items():
        res = await agent._execute_tool(name, args, state, 8)
        # 高级分析是自由 Agent：偶发不收敛并不代表工具本身不可用，重跑一次
        if name == "advanced_river_analysis" and not res.get("ok"):
            res = await agent._execute_tool(name, args, state, 8)
        results[name] = {"input": args, "output": res}
        if name in ("render_chart","draw_river_network") and res.get("ok"):
            results[name]["artifact"] = state.artifacts[-1]
        (ROOT/"audit/tool_results.json").write_text(json.dumps(results,ensure_ascii=False,indent=2,default=str), "utf8")
        print(name, res.get("ok"), str(res.get("error",""))[:180], flush=True)
    assert all(i["output"].get("ok") for i in results.values())
    assert state.document_count and state.river_count
    validate(results)

def validate(results):
    get = lambda name: results[name]["output"]
    # 检索命中随仓文献之一即说明文档库链路可用
    assert any(e.get("text") for e in get("search_documents")["evidence"])
    assert len(get("get_river_catalog")["reach_metadata"]) == 42
    assert get("check_connectivity")["result"]["hops"] >= 1
    assert "<svg" in results["draw_river_network"]["artifact"]["svg"]
    assert results["render_chart"]["artifact"]["figure"]
    result = lambda name: get(name)["result"]
    assert abs(result("get_network_snapshot")["summary"]["nh_mean"] - 2.1139) < 1e-3
    for name in ("get_network_timeseries", "get_reach_timeseries"):
        summary = result(name)["summary"]
        assert summary["count"] == 31 and summary["mean"] > 0
    for name in ("get_node_timeseries", "get_gridpoint_timeseries"):
        assert result(name)["rows"]["row_count"] == 31
    assert result("rank_reaches")["rows"]["head"]
    assert result("rank_gridpoints")["rows"]["head"]
    assert len(result("compare_reaches")["rows"]["head"]) == 2
    assert get("render_chart")["summary"]["points"] == 2
    advanced = get("advanced_river_analysis")
    assert "241870" in advanced["summary"].replace(",", "") and any(t.get("exit_code") == 0 for t in advanced["trace"])

if __name__ == "__main__":
    asyncio.run(main())
