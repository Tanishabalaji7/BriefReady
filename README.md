# BriefReady

**Evidence-backed client requirement analysis and project brief generation for freelancers.**

> **Core Principle:** No assumption becomes a confirmed requirement without direct verbatim evidence from the client's original request and explicit human approval.

---

## What BriefReady Does

Freelancers regularly receive project requests across messy emails, chat threads, and multi-speaker conversations packed with subjective adjectives, missing metrics, hidden scope multipliers, and conflicting statements.

BriefReady preserves the client's original request verbatim and converts it into a structured, reviewable, evidence-backed workspace:

1. **Confirmed** — Explicit requirements supported directly by verbatim spans in the original text. Every extracted item starts unapproved (`approved: false`) and enters agreed scope **only** after explicit human approval.
2. **Unclear** — Ambiguous, risky, or contradictory requirements tagged with one of four exact categories:
   - `Subjective Adjective` (e.g., *modern*, *beautiful*, *professional*, *simple to use*)
   - `Missing Metric` (e.g., *ASAP*, *fast*, *affordable*, *high performance*)
   - `Hidden Scope Multiplier` (e.g., *simple login system*, *payments*, *admin panel*)
   - `Contradiction` (e.g., *launch next week* vs. *launch date is June 15*)
3. **Missing** — Important project decisions absent from the client request (flagged strictly as open decisions to clarify — never fabricated as requirements or paired with fake evidence).

---

## Main Features (Round 2 MVP)

- **Split-View Analysis Workspace**: Original verbatim client request on the left; three distinct analysis columns (**Confirmed**, **Unclear**, **Missing**) on the right.
- **Index-Based Interactive Highlighting**: Renders Green (Confirmed), Amber (Unclear), and Red (Contradiction) highlights by slicing the untouched original string using backend-computed `[start, end]` character offsets (never `String.replace()`), enforcing strict overlap priority: `Contradiction > Unclear > Confirmed`.
- **Two-Way Click Tracing**: Clicking a card scrolls to and focuses its exact phrase in the original text; clicking any highlight selects and scrolls to its matching card via stable item IDs.
- **Prioritized Clarification Questions**: Contradictions are always sorted first (`Priority 1`), with one-click **Copy Questions** formatted for sending directly to clients.
- **Manual Client Answer & Explicit Approval Workflow**: Paste client answers inline on Unclear or Missing cards. Pasting **never** auto-approves; only clicking **Approve** promotes the item into Confirmed while keeping original wording and post-request clarifications cleanly separated.
- **Editable Project Brief**: Refine the brief title, scope notes, approved requirement wording, deliverables checklist, and copyable text. Unresolved items and missing decisions remain explicitly marked **"To be confirmed"**.
- **Publication-Grade A4 PDF Export**: Downloads a clean ReportLab PDF preserving scope discipline, verbatim original request (flowing cleanly across pages), page numbers, Unicode handling, and a non-legal-contract scoping disclaimer.
- **Resilient Fallback Mode**: Works even when `GEMINI_API_KEY` is missing, Gemini is unreachable, times out, or returns malformed output, clearly displaying when Fallback Mode is active.
- **Light / Dark Theme Toggle & Responsive Design**: Accessible BriefReady Navy/Blue/Cream palette across desktop and mobile viewports.

---

## Technology Stack

| Layer | Technologies |
| --- | --- |
| **Frontend** | React 18, Vite 6, JavaScript (JSX), CSS Design Tokens, Lucide Icons, Vitest + React Testing Library |
| **Backend** | Python 3.13+, FastAPI, Pydantic v2, Uvicorn, ReportLab, Pytest, HTTPX, PyPDF |
| **AI Integration** | Google Gemini API via official `google-genai` SDK (server-side only) |
| **State & Data** | Session-scoped in-memory frontend state (no database, no login/auth in Round 2) |

---

## Architecture

```text
BriefReady/
├── backend/
│   ├── app/
│   │   ├── config.py                  # Env configuration & safe logging
│   │   ├── main.py                    # FastAPI app, CORS, validation handlers
│   │   ├── routes/
│   │   │   ├── health.py              # GET  /api/health
│   │   │   ├── analyze.py             # POST /api/analyze
│   │   │   └── export.py              # POST /api/export-pdf
│   │   ├── schemas/
│   │   │   ├── analysis.py            # Strict Pydantic schemas for AI & API responses
│   │   │   └── export.py              # Strict Pydantic schemas for PDF export
│   │   ├── services/
│   │   │   ├── gemini_analyzer.py     # google-genai SDK integration & system prompt
│   │   │   ├── fallback_analyzer.py   # Deterministic rule-based fallback analyzer
│   │   │   ├── analysis_pipeline.py   # Orchestration, span verification & sorting
│   │   │   └── pdf_exporter.py        # ReportLab A4 PDF generator
│   │   └── utils/
│   │       └── span_matcher.py        # Normalized-to-original character offset matcher
│   ├── tests/
│   │   ├── test_span_matcher.py
│   │   ├── test_analysis.py
│   │   └── test_pdf_export.py
│   ├── requirements.txt
│   └── .env.example
├── frontend/
│   ├── src/
│   │   ├── components/                # TopNav, InputStage, AnalysisSummaryBar, OriginalRequestPane, AnalysisColumns, QuestionsPanel, BriefEditorPanel
│   │   ├── hooks/                     # useTheme
│   │   ├── services/                  # api.js (configurable VITE_API_BASE_URL)
│   │   ├── styles/                    # tokens.css & global.css
│   │   ├── utils/                     # highlightSpans.js, briefFormatter.js, sampleRequests.js
│   │   ├── __tests__/                 # highlightSpans.test.js & App.test.jsx
│   │   ├── App.jsx
│   │   └── main.jsx
│   ├── package.json
│   ├── vite.config.js
│   ├── vercel.json
│   └── .env.example
├── render.yaml                        # Backend deployment blueprint (Render)
├── .env.example
├── .gitignore
└── README.md
```

---

## Key Technical Components

### 1. Normalized Evidence Span Matcher (`backend/app/utils/span_matcher.py`)
- Never trusts AI-generated offsets and never modifies the original request text.
- Builds a normalized projection alongside a parallel `index_map` mapping every normalized character index back to its exact index in the untouched original string.
- Handles case differences, collapsed whitespace/newline runs, and smart-quote vs. straight-quote differences while returning exact `[start, end]` offsets into the unmodified original string.
- Disambiguates repeated occurrences deterministically: prefers alphanumeric word-boundary matches, ranks by sentence-weighted contextual token overlap, prefers unused spans, and tie-breaks by earliest document position.
- Drops any Confirmed or Unclear item whose `evidence_phrase` cannot be located in the original request, increments `dropped_count`, and removes orphaned questions referencing dropped items.

### 2. Google Gemini Integration (`backend/app/services/gemini_analyzer.py`)
- Uses the official `google-genai` SDK with `GEMINI_API_KEY` loaded exclusively on the backend.
- Requests structured JSON output (`response_mime_type="application/json"`) under strict system instructions prohibiting invented requirements or fake evidence.
- Enforces configurable timeouts (`GEMINI_TIMEOUT_SECONDS`) and strict Pydantic schema validation before passing items through the span matcher.
- Forces `approved = False` server-side for all extracted Confirmed items.

### 3. Deterministic Rule-Based Fallback (`backend/app/services/fallback_analyzer.py`)
- Activates automatically when `GEMINI_API_KEY` is missing/placeholder, Gemini errors or times out, or AI JSON fails validation.
- Detects subjective adjectives, missing metrics, hidden scope multipliers, conflicting dates/budgets/feature toggles, explicit confirmed requirements, and contextually relevant missing decisions.
- Flows through the exact same normalized span matcher and sets `analysis_mode: "fallback"` so the UI clearly notifies the user.

### 4. ReportLab PDF Export (`backend/app/services/pdf_exporter.py`)
- Generates A4 PDFs styled in BriefReady's Midnight Navy / Electric Periwinkle / Steel Blue palette.
- Registers Unicode-capable TrueType fonts (with `Helvetica` fallback) and XML-escapes all user input safely.
- Flows arbitrarily long verbatim original requests cleanly across multiple pages with repeating table headers, page numbers (`Page X of Y`), and a working-document non-legal-contract footer disclaimer.

---

## Local Installation & Setup

### Prerequisites
- Python 3.11+ (tested on Python 3.13.2)
- Node.js 20+ and npm (tested on Node 24.14.0, npm 11.9.0)

### 1. Backend Setup
```bash
cd BriefReady/backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```
Edit `BriefReady/backend/.env` and set your `GEMINI_API_KEY` (leave it blank to run in deterministic Fallback Mode).

### 2. Frontend Setup
```bash
cd BriefReady/frontend
npm install
cp .env.example .env
```
Keep `VITE_API_BASE_URL=` empty for local development so Vite proxies `/api/*` directly to `http://127.0.0.1:8000`.

---

## Running the Application Locally

### Option A: Single Localhost Link (Recommended — Unified App)
Build the React frontend and serve both the UI and FastAPI API from one URL (`http://localhost:8000`):
```bash
cd BriefReady
./start.sh
```
Open **`http://localhost:8000`** in your browser. Both the React workspace (`/`) and FastAPI endpoints (`/api/analyze`, `/api/export-pdf`, `/api/health`) run together on port `8000`.

### Option B: Separate Dev Servers (Hot Reload)

#### Start the Backend (Terminal 1)
```bash
cd BriefReady/backend
source .venv/bin/activate
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```
API health check: `http://127.0.0.1:8000/api/health`

#### Start the Frontend (Terminal 2)
```bash
cd BriefReady/frontend
npm run dev
```
Open `http://localhost:5173` in your browser.

---

## Running Tests

### Backend Tests (Pytest — 21 tests)
```bash
cd BriefReady/backend
source .venv/bin/activate
PYTHONPATH=. pytest -v tests
```

### Frontend Tests (Vitest — 9 tests)
```bash
cd BriefReady/frontend
npm test
```

### Frontend Production Build Check
```bash
cd BriefReady/frontend
npm run build
```

---

## Deployment Readiness

BriefReady is configured for public deployment with zero hardcoded local paths and zero login requirements:

- **Backend (Render / Railway / Fly.io)**:
  - Use the included `render.yaml` blueprint (or deploy `BriefReady/backend` with start command `uvicorn app.main:app --host 0.0.0.0 --port $PORT`).
  - Set environment variables on the host:
    - `GEMINI_API_KEY=<your-google-gemini-api-key>` (server-side secret only)
    - `GEMINI_MODEL=gemini-3.5-flash-lite`
    - `ALLOWED_ORIGINS=https://your-frontend-domain.vercel.app`
- **Frontend (Vercel / Netlify / Cloudflare Pages)**:
  - Deploy `BriefReady/frontend` (includes `vercel.json`).
  - Set build environment variable:
    - `VITE_API_BASE_URL=https://your-backend-domain.onrender.com`
  - Ensure `ALLOWED_ORIGINS` on the backend includes your deployed frontend origin so `/api/analyze` and `/api/export-pdf` (with `Content-Disposition` exposed) work seamlessly across origins.

---

## Current Limitations (Round 2 Scope)

- **Session-only state**: Per Round 2 boundaries, there is no database persistence or user authentication; refreshing or resetting clears the active brief.
- **Manual client clarification**: Clarification Links, public client mini-forms, and Slack/email integrations are intentionally deferred to Round 3.
- **Fallback semantics**: Deterministic fallback catches common patterns reliably, but live semantic reasoning requires configuring a valid `GEMINI_API_KEY` on the backend.

