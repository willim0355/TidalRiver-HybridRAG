import asyncio
import json
import os
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "backend"))
os.environ["NO_PROXY"] = ",".join(filter(None, [os.getenv("NO_PROXY"), "localhost", "127.0.0.1"]))
from fastapi.testclient import TestClient
from api.main import app
from agent.unified_agent import stream_answer

async def run():
    with TestClient(app) as client:
        response = client.get("/api/health")
        response.raise_for_status()
        health = response.json()
        assert health["status"] == "ok" and health["index"]["count"] > 0
        q = "请查阅文献，说明河段日均氨氮与全网日均氨氮分别如何计算，并查询数据库，给出2023年1月1日全网日均氨氮浓度。分别标注文献和数据库来源。"
        async for event in stream_answer(q, temperature=0):
            if event["event"] == "final":
                data = event["data"]
                refs = [r["citation_id"] for r in data["references"]]
                answer = data["answer"]
                print([(t.get("name"),str(t.get("error",""))[:80]) for t in data.get("tool_calls",[])],refs,answer,flush=True)
                assert any(r.startswith("C") for r in refs) and any(r.startswith("N") for r in refs)
                assert "0.2" in answer and "平均" in answer
                (root/"audit/mixed_answer.json").write_text(json.dumps({"question":q,"answer":answer,"references":refs},ensure_ascii=False,indent=2),"utf8")
                return
        raise RuntimeError("未收到最终回答")
asyncio.run(run())
