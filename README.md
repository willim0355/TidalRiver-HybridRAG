# TidalRiver-HybridRAG

English · [简体中文](README.zh-CN.md)

TidalRiver-HybridRAG is a dual-source question-answering platform for tidal river-network data. It combines a retrieval-augmented generation (RAG) pipeline over monitoring documents with a live relational database of water-quality measurements, so a single question can be answered from both written sources and structured data at once.

A question such as *"How is a reach-average concentration defined, and what was the network-wide average ammonia nitrogen on 1 January?"* is answered in one pass: the platform finds the definition in the documents, queries the database for the value, and marks each part of the answer with its origin — `[C1]` for the cited document passage and `[N1]` for the database result.

## Architecture

The platform runs as two processes that communicate over HTTP.

- **Frontend** — a React single-page application served by Vite. It provides the chat interface (with a choice of local or cloud models), document library, river-network viewer, retrieval settings, and record export.
- **Backend** — a FastAPI service that hosts the retrieval index, the database tools, and the answering pipeline.

The answering pipeline works in three roles:

1. **Planner** decides which tools a question needs. The [tool dispatcher](backend/agent/unified_agent.py) exposes 14 interfaces covering document search, database queries, statistics, and river-network lookups.
2. **Answer model** drafts a response from the collected evidence and attaches a citation to every claim.
3. **Reviewer** checks the draft against the evidence and triggers a rewrite when it finds an unsupported or missing statement.

Document retrieval uses bge-m3 embeddings stored in a Chroma index together with BM25 lexical matching, fused by reciprocal rank fusion. Database answers come from read-only queries through the river-network service; the advanced analysis tool extends this to model-generated queries for multi-step questions.

## Features

| Page | What you can do |
|---|---|
| 对话问答 (Chat) | Ask mixed questions and choose a cloud or local model below the input; answers cite documents as `[C1]`, `[C2]`… and database results as `[N1]`, `[N2]`…, with a side panel showing each source and a step timeline. |
| 归档 (Archive) | Review, archive, and unarchive past question runs. |
| 河网数据 (River data) | Browse the river-network topology, monitoring points, and water-quality records through a read-only map and tables. |
| 文档库 (Documents) | Inspect every indexed document, its sections, and the stored chunks. |
| 上传文档 (Upload) | Add a document, embed it, and index it for retrieval. |
| 检索设置 (Retrieval settings) | View and adjust retrieval parameters and the active model configuration. |
| 导出记录 (Export) | Export question-and-answer records for offline use. |

## Screenshots

Chat — one question answered from both a document passage (`[C…]`) and the river database (`[N…]`), with the citation panel, step timeline, and generated chart/map:

![Chat with a mixed-source answer](docs/images/chat_answer.png)

| Chat welcome screen | 文档库 (Documents) |
|---|---|
| ![Chat welcome screen](docs/images/chat_overview.png) | ![Document library](docs/images/documents.png) |

| 河网数据 (River data) | 检索设置 (Retrieval settings) |
|---|---|
| ![River-network map](docs/images/river_data.png) | ![Retrieval settings](docs/images/settings.png) |

## Requirements

- Windows with PowerShell (the setup below targets Windows; the platform also runs on Linux and macOS with the equivalent shell commands).
- Python 3.11
- Node.js 22.12 or later (22.x series) and npm
- [Ollama](https://ollama.com) running locally, for document embeddings
- An OpenAI-compatible chat endpoint that supports tool calling (for example, a DeepSeek-compatible service)

## Setup

Place the checkout in a path that contains only ASCII characters; Chroma's index persistence is sensitive to non-ASCII paths on Windows. From the repository root:

~~~powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r backend/requirements.txt
Copy-Item backend/.env.example backend/.env
ollama pull bge-m3
~~~

Open `backend/.env` and set:

- `DEEPSEEK_API_KEY`, `DEEPSEEK_BASE_URL`, `DEEPSEEK_MODEL` — the chat endpoint used by the planner, answer, and reviewer roles. The endpoint must support tool calling.
- `OLLAMA_BASE_URL` — where Ollama serves document embeddings.
- `NO_PROXY` — set this so local requests bypass any system HTTP proxy.

## Run

Start the backend from `backend` with the virtual environment active:

~~~powershell
cd backend
python -m uvicorn api.main:app --port 8020
~~~

Start the frontend from `frontend` in a second terminal:

~~~powershell
cd frontend
npm ci
npm run dev
~~~

Open `http://127.0.0.1:5180` in a browser. The backend health and configuration endpoint is `http://127.0.0.1:8020/api/health`; the sidebar shows the embedding model, index size, and chat-endpoint status at a glance.

The bundled index contains Chinese documents on Suzhou River water-quality trends, water-quality assessment in the Yangpu reach of the Huangpu River, and a description of the river-network database itself. To rebuild the index from the Markdown files in [data/corpus](data/corpus), run the following from `backend` with the virtual environment active:

~~~powershell
python -m retrieval.build_index --no-vlm
~~~

## Try it

The bundled example database covers a 42-reach river network with simulated ammonia nitrogen from 1 January to 1 December 2023. The highest network-wide daily mean is on **30 August 2023**, about **2.11 mg/L**, which makes a convenient check: ask a question that needs both a document method and a database value, and confirm the answer cites both a `[C…]` passage and an `[N…]` query result.

To verify the tools and the mixed-source answer path programmatically, run from the repository root with both model services available:

~~~powershell
python audit/check_tools.py
python audit/check_mixed.py
~~~

The first calls all 14 tools and checks their outputs, including a live database query by the advanced analysis agent. The second asks one question through the full pipeline and checks that the answer draws on both documents and the database. Results are written to `audit/tool_results.json` and `audit/mixed_answer.json`.

## Data

The bundled SQLite database [data/river_clean.db](data/river_clean.db) is a self-contained example river network with 42 reaches, 75 nodes, 1,402 grid points, and 241,870 simulated daily ammonia records for 2023; it is unrelated to any study database and the values are model output, not field observations. Its schema is in [data/schema.sql](data/schema.sql). A smaller three-reach fixture ([data/examples/river_clean_demo.db](data/examples/river_clean_demo.db)) is available for quick checks; see [data/examples/README.md](data/examples/README.md).

## Security note

The advanced analysis tool runs model-generated commands on the host machine. Run the platform under a user account and working directory that are appropriate for that capability.

## License

Released under the MIT License; see [LICENSE](LICENSE).
