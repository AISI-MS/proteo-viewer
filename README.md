# Proteo-Viewer

**Evidence-Centric Interactive Visualization & MCP Server for Bottom-Up and Top-Down Proteomics**

[![Paper](https://img.shields.io/badge/ChemRxiv-10.26434%2Fchemrxiv.15012582%2Fv1-0d9488)](https://doi.org/10.26434/chemrxiv.15012582/v1)
[![Live Demo](https://img.shields.io/badge/Live%20Demo-msryzen--viewer.aisi--mz.xyz-16a34a)](https://msryzen-viewer.aisi-mz.xyz)
[![MSRyzen Demo](https://img.shields.io/badge/MSRyzen%20Demo-msryzen.aisi--mz.xyz-2563eb)](https://msryzen.aisi-mz.xyz)
[![MSRyzen Repo](https://img.shields.io/badge/Repo-MSRyzen-64748b)](https://github.com/AISI-MS/msryzen)
[![Python](https://img.shields.io/badge/Python-3.12%2B-3776ab)](#quick-start)

Proteo-Viewer is a local-first proteomics visualization web application with a built-in **Streamable HTTP MCP Server** (`/mcp/`). It works both **standalone** (native browser upload, local folder import, and interactive spectral/sequence inspection) and as an **external MCP visualization service** for [MSRyzen](https://github.com/AISI-MS/msryzen) or any MCP-compatible AI agent.

> **Online Demo:** Explore the preloaded datasets at **[msryzen-viewer.aisi-mz.xyz](https://msryzen-viewer.aisi-mz.xyz)** (and try the agent workbench at **[msryzen.aisi-mz.xyz](https://msryzen.aisi-mz.xyz)**).
>
> **Paper:** Yucheng Liao, Jubao Cheng, Zexu Xiao, Tao Yi, Jiaxiang Ding, Weijie Zhang. *MSRyzen: An Agentic Platform for Unified Proteomics Analysis and Evidence-Centric Visualization.* ChemRxiv (2026). [https://doi.org/10.26434/chemrxiv.15012582/v1](https://doi.org/10.26434/chemrxiv.15012582/v1)

---

## Features

- **Native Standalone Visualization & Data Import**:
  - **Bottom-Up (DDA / DIA)**: Overview QC, TIC/BPC chromatograms, DIA isolation windows, protein/peptide/match tables, offline sequence coverage, MS1/MS2 & XIC inspection (`DIA-NN`, `piDIA-CLIP`, raw/mzML).
  - **Top-Down**: Protein, proteoform, and PrSM tables with interactive fragment-ion annotation and mass-shift inspection (`TopPIC` / `TopFD` native & HTML bundles, `mzML`, `RAW`).
  - **Browser & CLI Ingestion**: Full native UI upload/folder import (`/api/v1/imports`, `/api/v1/import-uploads`) and CLI ingestion remain intact.
- **Additive Streamable HTTP MCP Endpoint (`/mcp/`)**:
  - Mounted alongside `/api/v1` in `back/app/main.py` without modifying native routes.
  - Exposes 4 high-level semantic tools for AI agents:
    - `viewer_status` — Check server health, database status, and public viewer URL
    - `list_datasets` — Search or list imported datasets and their available views
    - `import_dataset` — Import a local result directory or archive (Top-Down or Bottom-Up) and return ready view links
    - `get_dataset_link` — Resolve deep links to specific views (`overview`, `spectra`, `proteins`, `proteoforms`, `prsms`, `peptides`, `matches`, `coverage`, `chromatogram`)

---

## Quick Start

Requires **Python 3.12+** (`uv`), **Node.js 20+** (`pnpm`), and **PostgreSQL 14+**.

### 1. Initialize Database & Start Backend (REST API + MCP)

```bash
# Create database and apply schema
createdb Universal_Viewer
psql -h localhost -U postgres -d Universal_Viewer -f docs/universal_schema.sql

# Install Python dependencies and launch API + MCP server
cd back
uv sync
DATABASE_URL="postgresql+psycopg://postgres:postgres@localhost:5432/Universal_Viewer" \
VIEWER_PUBLIC_BASE_URL="http://127.0.0.1:18983" \
API_CORS_ORIGINS="http://127.0.0.1:18983,http://localhost:18983" \
uv run uvicorn app.main:app --host 127.0.0.1 --port 18982
```

- Health check: `http://127.0.0.1:18982/health`
- OpenAPI docs: `http://127.0.0.1:18982/docs`
- MCP endpoint: `http://127.0.0.1:18982/mcp/`

### 2. Start Frontend Web UI

```bash
cd front
pnpm install
VITE_API_BASE_URL="http://127.0.0.1:18982" pnpm dev --host 127.0.0.1 --port 18983
```

Open `http://127.0.0.1:18983` to browse or import datasets directly in the browser.

---

## Connect to MSRyzen via MCP

1. Start Proteo-Viewer backend (`18982`) and frontend (`18983`) as shown above.
2. In [MSRyzen](https://github.com/AISI-MS/msryzen), open **Settings → MCP Servers → Add Server**:
   - **Name**: `proteo-viewer`
   - **Transport**: `HTTP`
   - **URL**: `http://127.0.0.1:18982/mcp/`
   - **Timeout**: `60` s
3. Ask MSRyzen in chat to import and visualize your analysis results; returned viewer links open directly inside MSRyzen's right-hand preview pane.

---

## Citation

```bibtex
@article{liao2026msryzen,
  title   = {MSRyzen: An Agentic Platform for Unified Proteomics Analysis and Evidence-Centric Visualization},
  author  = {Liao, Yucheng and Cheng, Jubao and Xiao, Zexu and Yi, Tao and Ding, Jiaxiang and Zhang, Weijie},
  journal = {ChemRxiv},
  year    = {2026},
  doi     = {10.26434/chemrxiv.15012582/v1},
  url     = {https://doi.org/10.26434/chemrxiv.15012582/v1}
}
```
