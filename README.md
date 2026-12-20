<div align="center">

# BriefReady

### Evidence-Backed AI Client Requirement Analysis & Project Brief Generator

[![Live Demo](https://img.shields.io/badge/Live%20Demo-briefready--q8vu.onrender.com-4A1428?style=for-the-badge&logo=render&logoColor=FFF8E7)](https://briefready-q8vu.onrender.com/)
[![GitHub](https://img.shields.io/badge/GitHub-Tanishabalaji7%2FBriefReady-231019?style=for-the-badge&logo=github&logoColor=F5ECEF)](https://github.com/Tanishabalaji7/BriefReady)

<br />

[![React](https://img.shields.io/badge/React_18-20232A?style=flat-square&logo=react&logoColor=61DAFB)](https://react.dev/)
[![Vite](https://img.shields.io/badge/Vite_6-646CFF?style=flat-square&logo=vite&logoColor=white)](https://vite.dev/)
[![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Python](https://img.shields.io/badge/Python_3.12+-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Google Gemini](https://img.shields.io/badge/Google_Gemini-4285F4?style=flat-square&logo=googlegemini&logoColor=white)](https://ai.google.dev/)
[![SQLite](https://img.shields.io/badge/SQLite-003B57?style=flat-square&logo=sqlite&logoColor=white)](https://www.sqlite.org/)
[![ReportLab PDF](https://img.shields.io/badge/ReportLab_PDF-A5304F?style=flat-square&logo=adobeacrobatreader&logoColor=white)](https://www.reportlab.com/)
[![Docker](https://img.shields.io/badge/Docker-2496ED?style=flat-square&logo=docker&logoColor=white)](https://www.docker.com/)
[![Tests](https://img.shields.io/badge/Tests-47%20Passing-178054?style=flat-square&logo=pytest&logoColor=white)](#-running-tests)

<br />

> **Turn scattered emails, Slack threads, and contradictory client messages into structured, verbatim-verified, export-ready project briefs.**

</div>

---

## 🌐 Live Demo & Judge Access

> [!TIP]
> **Try BriefReady Live:** **[https://briefready-q8vu.onrender.com/](https://briefready-q8vu.onrender.com/)**
>
> - **Examiner Demo Account** *(pre-seeded with 3 sample analyses — portfolio, yoga studio, and bakery contradiction thread)*:
>   - **Email:** `demo@briefready.app`
>   - **Password:** `BriefReady2026!`
> - **Or** create your own account, **or** click **"Continue without saving"** to jump straight into the workspace without signing in.
> - *Hosted on Render's free tier — first visit after idle may take ~30 seconds to wake up.*

---

## 🎯 Core Principle

> [!IMPORTANT]
> **No assumption becomes a confirmed requirement without direct verbatim evidence from the client's original request and explicit human approval.**

BriefReady preserves the client's original message **unchanged** and classifies every extracted signal into three strict buckets:

| Category | Badge | What It Captures | Enters Final Brief? |
| :--- | :---: | :--- | :--- |
| **Confirmed** | ![Confirmed](https://img.shields.io/badge/Confirmed-%23178054?style=flat-square&logoColor=white) | Requirements explicitly stated in verbatim client text. Starts `approved: false`. | **Only after explicit human approval** |
| **Unclear** | ![Unclear](https://img.shields.io/badge/Unclear-%23FFC247?style=flat-square&labelColor=513500) | Vague adjectives, missing metrics, hidden scope multipliers, pending dependencies. | Marked **"To be confirmed"** until clarified & approved |
| **Contradiction** | ![Contradiction](https://img.shields.io/badge/Contradiction-%23C91841?style=flat-square) | Conflicting statements across messages (e.g. *"launch next week"* vs *"June 15"*). | **Sorted Priority P1**; overrides lower highlights |
| **Missing** | ![Missing](https://img.shields.io/badge/Missing-%23475569?style=flat-square) | Single-decision gaps absent from the request (budget, hosting, domain, pages). | Never invented as scope; flagged to clarify |

---

## 🔄 End-to-End Workflow

```mermaid
flowchart LR
    A["📩 Raw Client Request\n(Email / Chat / Thread)"] --> B["✨ Gemini AI Analysis\n(+ Rule-Based Fallback)"]
    B --> C["🔎 Normalized Span Matcher\n(Exact Original Offsets)"]
    C --> D["🗂️ Split-View Workspace\nHighlights ↔ Category Tabs"]
    D --> E["❓ Prioritized Questions\n(P1 Contradictions First)"]
    E --> F["✅ Paste Client Reply &\nExplicitly Approve"]
    F --> G["📄 Editable Brief &\nA4 ReportLab PDF Export"]
```

---

## ✨ Key Features

- 🧭 **Split-View Tabbed Workspace** — Sticky verbatim Original Client Request on the left; tabbed **Confirmed / Unclear / Missing** cards with live counts on the right.
- 🎨 **Index-Based Evidence Highlighting** — Slices the untouched original text via backend-verified `[start, end]` offsets (never `String.replace()`), with strict overlap priority (`Contradiction > Unclear > Confirmed`) and `2px` bottom category borders.
- 🔁 **Two-Way Click Tracing** — Click any card to focus its verbatim quote in the request; click any source highlight to auto-switch category tabs and scroll straight to its card.
- 🏷️ **Five Structured Ambiguity Tags** — `Subjective Adjective`, `Missing Metric`, `Hidden Scope Multiplier`, `Pending Dependency`, and `Contradiction`.
- ❓ **Prioritized Clarification Questions** — Gap-free `P1, P2, P3...` priorities (Contradictions first, then budget/scope blockers), consequence-based reasons, linked item IDs, and one-click **Copy Questions**.
- ✍️ **Manual Clarification & Explicit Approval** — Paste client replies directly on Unclear or Missing cards. Pasting **never** auto-approves; only clicking **Approve** promotes the item into Confirmed while separating original wording from later clarifications.
- 📄 **Editable Project Brief & A4 PDF Export** — Edit title, scope notes, approved items, and deliverables checklist, then download a clean ReportLab A4 PDF styled in Deep Burgundy with page numbers and Unicode font support.
- 👤 **Per-User Accounts & History Sidebar** — `bcrypt`-hashed email/password auth with signed `HttpOnly` `SameSite=Lax` cookies, rate-limited login, guest mode, collapsible sidebar grouped by `Today / Yesterday / Earlier`, debounced search with highlights, reload-time evidence integrity checks, Duplicate (text-only), and direct History PDF export.
- 🛡️ **Zero-Crash Deterministic Fallback** — Automatically falls back to rule-based analysis when `GEMINI_API_KEY` is absent, rate-limited, or unreachable, clearly indicating **Fallback Mode** in the UI.
- 🌓 **WCAG AA Light & Dark Themes** — Warm Cosmic Latte / Mocha Cream / Deep Burgundy light mode and high-contrast dark mode (every text pair ≥ `4.5:1`, every border ≥ `3.0:1`).

---

## 🎨 Visual Identity & Theme Palette

| Light Theme | Swatch | Dark Theme | Swatch |
| :--- | :---: | :--- | :---: |
| **Cosmic Latte** (Page) | ![#FFF8E7](https://img.shields.io/badge/%23FFF8E7-FFF8E7?style=flat-square) | **Midnight Plum** (Page) | ![#14090F](https://img.shields.io/badge/%2314090F-14090F?style=flat-square) |
| **Mocha Cream** (Panel) | ![#E8D5C4](https://img.shields.io/badge/%23E8D5C4-E8D5C4?style=flat-square) | **Dark Burgundy** (Panel) | ![#231019](https://img.shields.io/badge/%23231019-231019?style=flat-square) |
| **Warm White** (Card) | ![#FFFDF9](https://img.shields.io/badge/%23FFFDF9-FFFDF9?style=flat-square) | **Plum Surface** (Card) | ![#2E1824](https://img.shields.io/badge/%232E1824-2E1824?style=flat-square) |
| **Deep Burgundy** (Brand) | ![#4A1428](https://img.shields.io/badge/%234A1428-4A1428?style=flat-square) | **Crimson Rose** (Primary) | ![#A5304F](https://img.shields.io/badge/%23A5304F-A5304F?style=flat-square) |
| **Confirmed** | ![#178054](https://img.shields.io/badge/%23178054-178054?style=flat-square) | **Confirmed (Dark)** | ![#5BE3A0](https://img.shields.io/badge/%235BE3A0-5BE3A0?style=flat-square) |
| **Unclear** | ![#9A6700](https://img.shields.io/badge/%239A6700-9A6700?style=flat-square) | **Unclear (Dark)** | ![#FFC857](https://img.shields.io/badge/%23FFC857-FFC857?style=flat-square) |
| **Contradiction** | ![#C91841](https://img.shields.io/badge/%23C91841-C91841?style=flat-square) | **Contradiction (Dark)** | ![#FF8A8A](https://img.shields.io/badge/%23FF8A8A-FF8A8A?style=flat-square) |
| **Missing** | ![#475569](https://img.shields.io/badge/%23475569-475569?style=flat-square) | **Missing (Dark)** | ![#B8C4E0](https://img.shields.io/badge/%23B8C4E0-B8C4E0?style=flat-square) |

---

## 📁 Repository Structure

```text
BriefReady/
├── backend/
│   ├── app/
│   │   ├── config.py                  # Environment configuration & safe logging
│   │   ├── main.py                    # FastAPI app, CORS & unified SPA serving
│   │   ├── routes/                    # health, analyze, export, auth, history
│   │   ├── schemas/                   # Strict Pydantic v2 request/response models
│   │   ├── services/                  # gemini_analyzer, fallback_analyzer, analysis_pipeline,
│   │   │                              # pdf_exporter, auth_store, history_store
│   │   └── utils/
│   │       └── span_matcher.py        # Normalized-to-original character offset matcher
│   ├── tests/                         # 36 pytest tests
│   ├── requirements.txt
│   └── .env.example
├── frontend/
│   ├── src/
│   │   ├── components/                # TopNav, LoginScreen, HistorySidebar, InputStage,
│   │   │                              # AnalysisSummaryBar, OriginalRequestPane,
│   │   │                              # AnalysisColumns, QuestionsPanel, BriefEditorPanel
│   │   ├── hooks/                     # useTheme
│   │   ├── services/                  # api.js (cookie credentials + configurable base URL)
│   │   ├── styles/                    # tokens.css & global.css
│   │   ├── utils/                     # highlightSpans, evidenceCheck, briefFormatter
│   │   └── __tests__/                 # 11 Vitest + RTL tests
│   ├── package.json
│   ├── vite.config.js
│   ├── vercel.json
│   └── .env.example
├── Dockerfile                         # Multi-stage production build (React + FastAPI)
├── .dockerignore
├── render.yaml                        # Render Docker deployment blueprint
├── start.sh                           # Single-command local build & run script
├── .env.example
├── .gitignore
└── README.md
```

---

## 🚀 Local Setup & Quickstart

### Prerequisites
- **Python 3.11+**
- **Node.js 20+** and **npm**

### 1. Configure Backend
```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```
Edit `backend/.env`:
- `SESSION_SECRET` — **required**, any long random string (e.g. `openssl rand -hex 32`)
- `GEMINI_API_KEY` — optional (leave blank to run in deterministic Fallback Mode)
- `DEMO_EMAIL` / `DEMO_PASSWORD` — optional examiner demo account credentials

### 2. Configure Frontend
```bash
cd frontend
npm install
cp .env.example .env
```

### 3. Run Locally

#### Option A — Single Localhost URL (Recommended)
Builds the React frontend and serves both the UI and API at `http://localhost:8000`:
```bash
./start.sh
```

#### Option B — Separate Dev Servers (Hot Reload)
```bash
# Terminal 1 — Backend (http://127.0.0.1:8000)
cd backend && source .venv/bin/activate && uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload

# Terminal 2 — Frontend (http://localhost:5173)
cd frontend && npm run dev
```

---

## 🧪 Running Tests

```bash
# Backend test suite (36 tests: span matcher, analysis, PDF export, history, auth)
cd backend && source .venv/bin/activate && PYTHONPATH=. pytest -v tests

# Frontend test suite (11 tests: highlighting, tabbed workspace, auth & history)
cd frontend && npm test

# Frontend production build check
cd frontend && npm run build
```

---

## ☁️ Deployment

BriefReady ships as a **single-origin multi-stage Docker container** (FastAPI serves both the built React SPA and `/api/*` from one domain, so `HttpOnly; SameSite=Lax` session cookies work seamlessly over HTTPS).

### Deploy with Docker (Render Free Tier / Railway / Fly.io / Cloud Run)
```bash
docker build -t briefready .
docker run -p 8000:8000 \
  -e SESSION_SECRET="$(openssl rand -hex 32)" \
  -e GEMINI_API_KEY="your-gemini-api-key" \
  -e DEMO_EMAIL="demo@briefready.app" \
  -e DEMO_PASSWORD="BriefReady2026!" \
  -v briefready_data:/app/data \
  briefready
```

### Deploy Free on Render
1. Open [Render Dashboard](https://dashboard.render.com) → **New → Web Service** → connect this repo.
2. Select **Docker** runtime and **Free (\$0/month)** instance type.
3. Add `SESSION_SECRET`, `GEMINI_API_KEY`, `GEMINI_MODEL=gemini-3.5-flash-lite`, and optionally `DEMO_EMAIL` / `DEMO_PASSWORD`.
4. Click **Deploy Web Service** (health check at `/api/health`).

---

<div align="center">

Built with ❤️ using React, FastAPI, Google Gemini, SQLite & ReportLab.  
**[Launch BriefReady →](https://briefready-q8vu.onrender.com/)**

</div>
