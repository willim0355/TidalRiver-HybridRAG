# TidalRiver-HybridRAG

[English](README.md) · 简体中文

TidalRiver-HybridRAG 是一个面向潮汐河网的双来源问答平台。它把文献检索增强生成（RAG）与水质监测数据库结合起来，让同一个问题可以同时从文献和结构化数据中得到回答。

例如，用户问“河段日均浓度是怎样定义的？1 月 1 日全网的日均氨氮浓度又是多少？”。系统一次完成两件事：从文献中找到计算方法，从数据库中读取浓度，并在答案里标注每一部分的出处——`[C1]` 表示文献引文，`[N1]` 表示数据库结果。

## 系统架构

平台由两个进程组成，通过 HTTP 通信。

- **前端** —— 由 Vite 构建的单页应用，提供对话问答（可选本地或云端模型回答）、文档库、河网数据查看、检索设置和记录导出。
- **后端** —— FastAPI 服务，承载检索索引、数据库工具和问答流程。

问答流程分为三个角色：

1. **规划模型** 判断问题需要调用哪些工具。[工具调度模块](backend/agent/unified_agent.py) 提供 14 个接口，覆盖文献检索、数据库查询、统计计算和河网查询。
2. **作答模型** 根据收集到的证据起草回答，并为每处结论标注出处。
3. **审阅模型** 对照证据核查初稿，发现证据不足或遗漏时要求改写。

文献检索使用 bge-m3 向量（存放于 Chroma 索引）与 BM25 词法检索，经倒数排序融合（RRF）合并结果。数据库答案由河网服务以只读查询返回；高级分析工具在此基础上支持模型生成的多步查询。

## 功能

| 页面 | 用途 |
|---|---|
| 对话问答 | 提出需要文献和数据共同回答的问题；可在输入框下方选择云端或本地模型作答，答案用 `[C1]`、`[C2]`… 标注文献，用 `[N1]`、`[N2]`… 标注数据库结果，侧栏展示每一项来源，时间线呈现处理步骤。 |
| 归档 | 查看、归档和取消归档历次问答记录。 |
| 河网数据 | 以只读地图和表格浏览河网拓扑、监测点位与水质记录。 |
| 文档库 | 查看每篇已入库文档、其章节结构和存储的文本块。 |
| 上传文档 | 添加文档、生成向量并入库供检索使用。 |
| 检索设置 | 查看和调整检索参数与当前模型配置。 |
| 导出记录 | 导出问答记录以备离线使用。 |

## 界面示例

对话：一个问题同时引用文献片段（`[C…]`）与河网数据库结果（`[N…]`），右侧为引用来源，中部为处理步骤与自动生成的图表、河网图：

![混合来源问答](docs/images/chat_answer.png)

| 对话首页 | 文档库 |
|---|---|
| ![对话首页](docs/images/chat_overview.png) | ![文档库](docs/images/documents.png) |

| 河网数据 | 检索设置 |
|---|---|
| ![河网数据](docs/images/river_data.png) | ![检索设置](docs/images/settings.png) |

## 环境要求

- Windows 与 PowerShell（以下步骤以 Windows 为例；在 Linux 和 macOS 上使用等价的 shell 命令同样可运行）。
- Python 3.11
- Node.js 22.12 或更高版本（22.x 系列）及 npm
- 本地运行的 [Ollama](https://ollama.com)，用于生成文献向量
- 一个兼容 OpenAI 接口、支持工具调用的对话服务（例如兼容 DeepSeek 的服务）

## 安装

请将项目放在纯英文路径中，Chroma 在 Windows 下对非英文路径的索引入库较为敏感。从项目根目录执行：

~~~powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r backend/requirements.txt
Copy-Item backend/.env.example backend/.env
ollama pull bge-m3
~~~

打开 `backend/.env` 填写以下配置：

- `DEEPSEEK_API_KEY`、`DEEPSEEK_BASE_URL`、`DEEPSEEK_MODEL` —— 规划、作答和审阅三个角色使用的对话服务，需支持工具调用。
- `OLLAMA_BASE_URL` —— Ollama 提供文献向量的地址。
- `NO_PROXY` —— 使本机请求绕过系统 HTTP 代理。

## 运行

激活虚拟环境后，在 `backend` 中启动后端：

~~~powershell
cd backend
python -m uvicorn api.main:app --port 8020
~~~

另开一个终端，在 `frontend` 中启动前端：

~~~powershell
cd frontend
npm ci
npm run dev
~~~

浏览器打开 `http://127.0.0.1:5180` 即可使用。后端健康与配置接口位于 `http://127.0.0.1:8020/api/health`；左侧边栏会直接显示当前向量模型、索引条目数和对话服务状态。

随仓索引包含若干中文文档：苏州河水质时空变化特征、黄浦江杨浦段水质评价，以及河网数据库本身的说明。若要根据 [data/corpus](data/corpus) 中的 Markdown 文档重新建索引，请在激活虚拟环境后进入 `backend` 执行：

~~~powershell
python -m retrieval.build_index --no-vlm
~~~

## 试用

随仓示例数据库覆盖一个含 42 条河段的河网，保存 2023 年 1 月 1 日至 12 月 1 日的模拟氨氮浓度。全网日均值最高出现在 **2023 年 8 月 30 日**，约 **2.11 mg/L**，可以作为一个现成的核对点：提一个既需要文献方法、又需要数据库数值的问题，确认答案同时给出了 `[C…]` 文献引文和 `[N…]` 数据库结果。

若要以脚本方式核对工具与混合来源回答，在两个模型服务均可用时，从项目根目录执行：

~~~powershell
python audit/check_tools.py
python audit/check_mixed.py
~~~

第一项依次调用 14 个工具并核对输出，其中包括高级分析工具实际查询数据库的结果；第二项让系统完整走一遍问答流程，核对答案是否同时引用了文献与数据库。结果分别写入 `audit/tool_results.json` 和 `audit/mixed_answer.json`。

## 数据

随仓 SQLite 数据库 [data/river_clean.db](data/river_clean.db) 是一份自包含的示例河网：42 条河段、75 个节点、1,402 个网格点、241,870 条 2023 年氨氮模拟日值；它与任何研究数据库无关，数值为模型输出而非实测观测。表结构见 [data/schema.sql](data/schema.sql)。另有更小的三河段夹具 [data/examples/river_clean_demo.db](data/examples/river_clean_demo.db)，便于快速核对，详见 [data/examples/README.md](data/examples/README.md)。

## 安全说明

高级分析工具会在本机执行模型生成的命令。请在权限和目录范围适合此类操作的账户下运行平台。

## 许可

本项目采用 MIT 许可，详见 [LICENSE](LICENSE)。
