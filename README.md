# BriefReady

**Evidence-backed client requirement analysis and project brief generation for freelancers.**

> **Core Principle:** No assumption becomes a confirmed requirement without direct verbatim evidence from the client's original request and explicit human approval.

---

## What BriefReady Does

Freelancers regularly receive project requests across messy emails, chat threads, and multi-speaker conversations packed with subjective adjectives, missing metrics, hidden scope multipliers, pending dependencies, and conflicting statements.

BriefReady preserves the client's original request verbatim and converts it into a structured, reviewable, evidence-backed workspace:

1. **Confirmed** — Explicit requirements supported directly by verbatim spans in the original text. Every extracted item starts unapproved (`approved: false`) and enters agreed scope **only** after explicit human approval.
2. **Unclear** — Ambiguous, risky, dependent, or contradictory requirements tagged with exact categories:
   - `Subjective Adjective` (e.g., *modern*, *beautiful*, *professional*, *clean*)
   - `Missing Metric` (e.g., *ASAP*, *fast*, *affordable*, *high performance*)
   - `Hidden Scope Multiplier` (e.g., *simple login system*, *payments*, *admin panel*)
   - `Pending Dependency` (e.g., *I'll send the content*, *at the address I give you*)
   - `Contradiction` (e.g., *launch next week* vs. *launch date is June 15*)
3. **Missing** — Single-decision project questions absent from the client request (flagged strictly as open decisions to clarify — never fabricated as requirements or paired with fake evidence).

---

## Key Features

- **Split-View Tabbed Workspace**: Sticky verbatim Original Client Request on the left; tabbed **Confirmed / Unclear / Missing** panel with live item counts on the right.
- **Index-Based Interactive Highlighting**: Renders Green (Confirmed), Amber (Unclear), and Red (Contradiction) highlights by slicing the untouched original string using backend-computed `[start, end]` offsets (never `String.replace()`), enforcing strict overlap priority: `Contradiction > Unclear > Confirmed`, plus `2px` bottom category borders.
- **Two-Way Click Tracing**: Clicking a card scrolls to and focuses its exact phrase in the original request; clicking any source highlight automatically switches to the right category tab and scrolls to its matching card.
- **Prioritized Clarification Questions**: Contradictions sorted first (`P1`, gap-free numbering), every open Unclear/Missing item linked to a specific question with consequence-based reasons, and one-click **Copy Questions**.
- **Manual Clarification & Explicit Approval**: Paste client replies inline on Unclear or Missing cards. Pasting **never** auto-approves; only clicking **Approve** promotes the item into Confirmed while keeping original wording and post-request clarifications clearly separated.
- **Editable Project Brief & A4 PDF Export**: Edit brief title, notes, approved requirements, and deliverables checklist, then copy or download a publication-grade ReportLab A4 PDF styled in BriefReady's Deep Burgundy palette. Unresolved items stay marked **"To be confirmed"**.
- **Per-User Accounts & Analysis History**:
  - Email + password accounts (`bcrypt` salted hashes, signed `HttpOnly` `SameSite=Lax` 7-day session cookie, rate-limited login) plus **"Continue without saving"** guest mode and optional Examiner Demo account seeding (`DEMO_EMAIL` / `DEMO_PASSWORD`).
  - Collapsible left sidebar with Today / Yesterday / Earlier grouping, debounced search with match highlights, reload-time evidence verification, Duplicate (text-only copy), direct History PDF export, Delete, Clear All, and a Save History toggle.
- **Resilient Fallback Mode**: Automatically falls back to a deterministic rule-based analyzer when `GEMINI_API_KEY` is missing, Gemini times out, or AI JSON fails validation.
- **WCAG AA Light & Dark Themes**: Warm Cosmic Latte / Mocha Cream / Deep Burgundy light theme and high-contrast dark theme with dark scrollbars.

---

## Technology Stack

| Layer | Technologies |
| --- | --- |
| **Frontend** | React 18, Vite 6, JSX, CSS Design Tokens, Lucide Icons, Vitest + React Testing Library |
| **Backend** | Python 3.12+, FastAPI, Pydantic v2, Uvicorn, SQLite (`briefready.db`), bcrypt, ReportLab, Pytest |
| **AI Integration** | Google Gemini API via official `google-genai` SDK (server-side only) |
| **Deployment** | Multi-stage `Dockerfile`, `render.yaml` (single-origin full-stack), `frontend/vercel.json` |

---

## Repository Structure

```text
BriefReady/
├── backend/
│   ├── app/
│   │   ├── config.py                  # Environment configuration & safe logging
│   │   ├── main.py                    # FastAPI app, CORS, SPA static serving
│   │   ├── routes/
│   │   │   ├── health.py              # GET  /api/health
│   │   │   ├── analyze.py             # POST /api/analyze
│   │   │   ├── export.py              # POST /api/export-pdf
│   │   │   ├── auth.py                # /api/auth/register, login, logout, me, demo-info
│   │   │   └── history.py             # /api/history CRUD, search, duplicate, PDF export
│   │   ├── schemas/                   # Strict Pydantic models (analysis, export, auth, history)
│   │   ├── services/
│   │   │   ├── gemini_analyzer.py     # google-genai SDK integration & prompt rules
│   │   │   ├── fallback_analyzer.py   # Deterministic rule-based fallback analyzer
│   │   │   ├── analysis_pipeline.py   # Orchestration, span verification, coverage & sorting
│   │   │   ├── pdf_exporter.py        # ReportLab A4 PDF generator
│   │   │   ├── auth_store.py          # bcrypt password auth, signed cookies, demo seeding
│   │   │   └── history_store.py       # Parameterised SQLite per-user history store
│   │   └── utils/
│   │       └── span_matcher.py        # Normalized-to-original character offset matcher
│   ├── tests/                         # 36 pytest tests (span, analysis, pdf, history, auth)
│   ├── requirements.txt
│   └── .env.example
├── frontend/
│   ├── src/
│   │   ├── components/                # TopNav, LoginScreen, HistorySidebar, InputStage, AnalysisSummaryBar, OriginalRequestPane, AnalysisColumns, QuestionsPanel, BriefEditorPanel
│   │   ├── hooks/                     # useTheme
│   │   ├── services/                  # api.js (cookie credentials + configurable VITE_API_BASE_URL)
│   │   ├── styles/                    # tokens.css & global.css
│   │   ├── utils/                     # highlightSpans.js, evidenceCheck.js, briefFormatter.js, sampleRequests.js
│   │   ├── __tests__/                 # 11 Vitest tests (highlightSpans, App, History)
│   │   ├── App.jsx
│   │   └── main.jsx
│   ├── package.json
│   ├── vite.config.js
│   ├── vercel.json
│   └── .env.example
├── Dockerfile                         # Multi-stage production build (React + FastAPI)
├── .dockerignore
├── render.yaml                        # One-click Render Web Service blueprint (Docker)
├── start.sh                           # Single-command local build & run script
├── .env.example
├── .gitignore
└── README.md
```

---

## Local Setup & Run Instructions

### Prerequisites
- Python 3.11+
- Node.js 20+ and npm

### 1. Backend Setup
```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```
Edit `backend/.env` and set:
- `SESSION_SECRET` (required — any long random string, e.g. `openssl rand -hex 32`)
- `GEMINI_API_KEY` (optional — leave blank to run in deterministic Fallback Mode)
- `DEMO_EMAIL` / `DEMO_PASSWORD` (optional — seeds an examiner demo account with 3 sample analyses on startup)

### 2. Frontend Setup
```bash
cd frontend
npm install
cp .env.example .env
```

### 3. Run Locally

#### Option A: Single Localhost URL (Recommended)
Builds the React app and serves both the UI and API from `http://localhost:8000`:
```bash
./start.sh
```

#### Option B: Separate Dev Servers (Hot Reload)
Terminal 1 (Backend on `:8000`):
```bash
cd backend
source .venv/bin/activate
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```
Terminal 2 (Frontend on `:5173`, proxies `/api/*` to `:8000`):
```bash
cd frontend
npm run dev
```

---

## Running Tests

### Backend Tests (36 tests)
```bash
cd backend
source .venv/bin/activate
PYTHONPATH=. pytest -v tests
```

### Frontend Tests (11 tests) & Production Build
```bash
cd frontend
npm test
npm run build
```

---

## Deployment

BriefReady is packaged for **single-origin production deployment** (FastAPI serves both the compiled React SPA and `/api/*` from one domain, so `HttpOnly; SameSite=Lax` session cookies work cleanly without cross-site cookie issues).

### Option 1: Docker (Any Cloud Host — Render, Railway, Fly.io, Cloud Run)
```bash
docker build -t briefready .
docker run -p 8000:8000 \
  -e SESSION_SECRET="$(openssl rand -hex 32)" \
  -e GEMINI_API_KEY="your-gemini-api-key" \
  -v briefready_data:/app/data \
  briefready
```
Open `http://localhost:8000` (health check at `/api/health`).

### Option 2: Render (One-Click Blueprint)
1. Push this repository to GitHub.
2. In Render, choose **New → Blueprint** and select this repository (`render.yaml` is auto-detected).
3. Provide `GEMINI_API_KEY` (and optionally `DEMO_EMAIL` / `DEMO_PASSWORD`); Render auto-generates `SESSION_SECRET` and builds the `Dockerfile`.

### Option 3: Split Frontend (Vercel) + Backend (Render/Railway)
- Deploy `frontend/` to Vercel (uses `frontend/vercel.json`) with `VITE_API_BASE_URL=https://your-backend-url`.
- Set `ALLOWED_ORIGINS=https://your-vercel-domain` on the backend.
