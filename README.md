# <p align="center"><img src="https://raw.githubusercontent.com/tandpfun/skill-icons/main/icons/FastAPI.svg" width="48" height="48" alt="FastAPI" /> ShefaGuide AI (دليل شفاء الذكي) <img src="https://raw.githubusercontent.com/tandpfun/skill-icons/main/icons/React-Dark.svg" width="48" height="48" alt="React" /></p>

<p align="center">
  <b>Production-Grade Agentic Clinical Triage & Specialist Referral Gateway Optimized for Egyptian Arabic</b><br>
  <i>Developed as a Flagship Capstone Project for the Digital Egypt Pioneers Initiative (DEPI) — AI Track</i>
</p>

<p align="center">
  <img src="https://readme-typing-svg.demolab.com?font=Fira+Code&weight=600&size=20&duration=3000&pause=1000&color=00D26A&center=true&vCenter=true&multiline=true&width=750&height=70&lines=PII+Scrubbing+%E2%80%A2+Sub-Millisecond+Red-Flag+Escalation;Egyptian+Dialect+Normalizer+%E2%80%A2+Hybrid+RAG+over+WHO+%26+NHS+Corpus;LangGraph+State+Machine+%E2%80%A2+Real-Time+SSE+Emergency+Streaming" alt="Typing SVG" />
</p>

<p align="center">
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3.11%20%7C%203.12%20%7C%203.13-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python" /></a>
  <a href="https://fastapi.tiangolo.com/"><img src="https://img.shields.io/badge/FastAPI-0.131.0-009688?style=for-the-badge&logo=fastapi&logoColor=white" alt="FastAPI" /></a>
  <a href="https://langchain-ai.github.io/langgraph/"><img src="https://img.shields.io/badge/LangGraph-State%20Machine-FF6F00?style=for-the-badge&logo=diagram&logoColor=white" alt="LangGraph" /></a>
  <a href="https://qdrant.tech/"><img src="https://img.shields.io/badge/Qdrant-Hybrid%20RAG-DC2626?style=for-the-badge&logo=qdrant&logoColor=white" alt="Qdrant" /></a>
  <a href="https://react.dev/"><img src="https://img.shields.io/badge/React%2019-Vite%20%2B%20Tailwind-61DAFB?style=for-the-badge&logo=react&logoColor=black" alt="React 19" /></a>
  <a href="https://www.docker.com/"><img src="https://img.shields.io/badge/Docker-Compose%20Ready-2496ED?style=for-the-badge&logo=docker&logoColor=white" alt="Docker" /></a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Clinical_SLOs-100%25_PASSED-00C853?style=flat-square&logo=checkmarx&logoColor=white" alt="SLO Status" />
  <img src="https://img.shields.io/badge/Emergency_Recall-100.00%25-brightgreen?style=flat-square" alt="Recall" />
  <img src="https://img.shields.io/badge/Specialty_Accuracy-89.20%25-brightgreen?style=flat-square" alt="Accuracy" />
  <img src="https://img.shields.io/badge/PII_Scrubbing_Benchmark-0.00%25-success?style=flat-square" alt="PII scrubbing benchmark" />
  <img src="https://img.shields.io/badge/Latest_Pytest_Run-379_Passed-blue?style=flat-square" alt="Latest pytest run" />
  <img src="https://img.shields.io/badge/License-MIT-lightgrey?style=flat-square" alt="License" />
</p>

---

## 📑 Table of Contents

- [Overview & Clinical Mission](#-overview--clinical-mission)
- [System Architecture & Flow](#-system-architecture--flow)
- [Recent Product & Deployment Updates](#-recent-product--deployment-updates)
- [Core Engineering Innovations](#-core-engineering-innovations)
  - [1. Multi-Tier PII Scrubbing & Data Minimization](#1-multi-tier-pii-scrubbing--data-minimization)
  - [2. Sub-Millisecond Deterministic Red Flags & The Supremacy Rule](#2-sub-millisecond-deterministic-red-flags--the-supremacy-rule)
  - [3. Egyptian Colloquial Medical Normalizer](#3-egyptian-colloquial-medical-normalizer)
  - [4. High-Recall Qdrant Hybrid RAG (Dense + BM25)](#4-high-recall-qdrant-hybrid-rag-dense--bm25)
  - [5. LangGraph Agentic State Machine](#5-langgraph-agentic-state-machine)
  - [6. Fault-Tolerant Voice Pipeline & Safe Fallbacks](#6-fault-tolerant-voice-pipeline--safe-fallbacks)
  - [7. Real-Time Emergency SSE Broadcast & Supervisor Dashboard](#7-real-time-emergency-sse-broadcast--supervisor-dashboard)
  - [8. GPS-Based Hospital Recommendations](#8-gps-based-hospital-recommendations)
- [Verified DEPI SLO Benchmarks](#-verified-depi-slo-benchmarks)
- [Interactive UI Showcase](#-interactive-ui-showcase)
- [Repository Anatomy](#-repository-anatomy)
- [Quick Start Guide](#-quick-start-guide)
  - [Option A: Production Full Stack (Docker Compose)](#option-a-production-full-stack-docker-compose)
  - [Option B: Lightweight Local Run (No Docker Required)](#option-b-lightweight-local-run-no-docker-required)
  - [Frontend Setup (React 19 + Tailwind CSS)](#frontend-setup-react-19--tailwind-css)
  - [Railway Backend + Vercel Frontend](#railway-backend--vercel-frontend)
- [Clinical Evaluation & Quality Assurance](#-clinical-evaluation--quality-assurance)
- [API Reference](#-api-reference)
- [Architecture Decision Records (ADRs)](#-architecture-decision-records-adrs)
- [Medical Ethics & Disclaimer](#-medical-ethics--disclaimer)

---

## 💡 Overview & Clinical Mission

In Egypt, patients rarely articulate acute medical symptoms using Modern Standard Arabic (MSA) or formal clinical terminology. Instead, they rely on metaphorical colloquial expressions such as:
- *"طابوقة كابسة على صدري"* (A cinder block crushing my chest — acute myocardial infarction)
- *"كرشة نفس وفرفرة"* (Suffocating dyspnea / impending respiratory failure)
- *"فم المعدة قافش عليا"* (Epigastric spasm / acute gastrointestinal presentation)
- *"ودني بتصفر والدنيا بتلف"* (Acute vestibular vertigo / tinnitus)
- *"حرقان زي السكاكين في بطني"* (Peritonitis / acute abdomen)

General-purpose LLMs struggle with these idioms, introducing dangerous hallucinations, prescription liability, or critical delays. **ShefaGuide AI** bridges this gap by combining **deterministic clinical guardrails**, an **Egyptian medical slang ontology**, and **authoritative hybrid retrieval** from WHO, NHS, and Mayo Clinic guidelines.

### 🛡️ Ethical Guardrails
- 🚫 **Strict Prohibition of Definitive Diagnoses:** The system never issues definitive statements like *"You have hepatitis"* or *"Your diagnosis is asthma"*.
- 🚫 **Zero Medication or Dosage Prescriptions:** Absolute programmatic ban on proposing medication names (e.g., Augmentin, Cataflam, Panadol) or dosage schedules.
- 🚑 **Instant Emergency Escalation:** Deterministic rules immediately elevate acute presentations to Level 4 emergency care without LLM latency.
- 🔒 **PII Scrubbing & Data Minimization:** Direct identifiers are scrubbed from clinical audit records and model-bound contexts where applicable. Signed-in account workspaces intentionally store sensitive health information in PostgreSQL; guests keep their workspace in browser storage.

---

## 🏛️ System Architecture & Flow

```mermaid
flowchart TD
    classDef client fill:#E0F2FE,stroke:#0284C7,stroke-width:2px,color:#0369A1;
    classDef safety fill:#FEE2E2,stroke:#EF4444,stroke-width:2px,color:#991B1B;
    classDef agent fill:#FEF3C7,stroke:#F59E0B,stroke-width:2px,color:#92400E;
    classDef output fill:#DCFCE7,stroke:#10B981,stroke-width:2px,color:#065F46;
    classDef storage fill:#F3E8FF,stroke:#9333EA,stroke-width:2px,color:#6B21A8;

    Patient(["👤 Egyptian Patient (Voice / Text)"]):::client --> Gateway["🚀 FastAPI Gateway Core"]:::client
    
    subgraph S1 ["1. PII Scrubbing & Deterministic Safety Shield"]
        Gateway --> PII["🛡️ PII Scrubber (14-digit National ID & Egyptian Phones)"]:::safety
        PII --> InputVal["🛑 Input Validator (Prompt Injection & Drug Banning)"]:::safety
        PII --> FastRF{"⚡ Deterministic Red Flags (Zero-LLM)"}:::safety
    end

    FastRF -->|Emergency Detected Level 4| Escalation["🚨 Level 4 Emergency Escalation"]:::safety
    Escalation --> SSE["📡 Real-Time SSE Broadcaster (/stream)"]:::storage
    Escalation --> AuditDB[("💾 PostgreSQL Scrubbed Audit DB")]:::storage

    FastRF -->|Non-Emergency Presentation| LangGraphNode["2. LangGraph Orchestrator"]:::agent

    subgraph S2 ["2. Dialect Understanding & Hybrid RAG"]
        LangGraphNode --> Slang["🇪🇬 Egyptian Slang Normalizer (Fast Regex Ontology)"]:::agent
        Slang --> Qdrant["🔍 Qdrant Hybrid Search (Dense BGE-M3 + Sparse BM25)"]:::agent
        Qdrant --> Guidelines[("📚 WHO / NHS / Mayo Clinic Guidelines")]:::storage
        Qdrant --> LLM["🤖 Gemini 2.5 Flash Agentic Clinical Router"]:::agent
        LLM --> Supremacy{"⚖️ The Supremacy Rule: max(rule, llm)"}:::agent
    end

    Supremacy --> ResponseCard["3. Structured TriageCard Output"]:::output
    ResponseCard --> AuditDB
    ResponseCard --> FrontendUI["💻 React 19 RTL UI / Supervisor Dashboard"]:::client
```

---

## ✨ Recent Product & Deployment Updates

### Hospital directory and provenance
- The runtime directory contains **612 OpenStreetMap-listed records**, with at least one record in each of Egypt's 27 governorates. This is community-contributed map data—not an officially approved or independently verified directory, and not an exhaustive list of every hospital.
- `scripts/enrich_hospitals.py` fetches or processes a saved Overpass snapshot, applies name/classification and coordinate filters, assigns governorates, deduplicates matching records within 250 meters, and writes source metadata. Raw data and ODbL attribution are documented in [`data/README.md`](data/README.md).
- Pharmacy and veterinary facilities, individual doctor/dentist records, and diagnostic or radiology centers without an explicit hospital name are excluded. Clinic and `healthcare=centre` objects are accepted only when a primary name contains `مستشفى`, `مستشفي`, or `Hospital`.
- Hospital availability, emergency services, phone numbers, and source classifications can be incomplete or out of date. Do not treat OSM coverage as proof of official status or current emergency capability.

### Patient experience and account workspace
- The Arabic RTL triage experience supports voice and text input, clearer triage-card summaries, a three-step homepage guide, responsive level badges, and voice pause/review/send controls.
- The history archive orders cards by urgency (levels 4 to 1), shows live category counts, supports individual card deletion, and lets a user restore a deleted card from its chat. Sample cards are limited to an empty guest archive.
- Authenticated users' sessions, saved assessment cards, and medical profile are synchronized with the account workspace in PostgreSQL. Guest workspaces remain in browser `localStorage`; account data is sensitive health information and must be protected accordingly.

### Admin review and deployment
- The admin dashboard provides triage and emergency-alert metrics, filters and CSV export for escalation records, and a hospital review tab to enable/disable recommendations and save review notes. Hospital data itself remains in the JSON directory; PostgreSQL stores review overrides.
- `railway.json`, `frontend/vercel.json`, and `.env.example` provide deployment starting points for Railway (API) and Vercel (frontend). Configure `DATABASE_URL`, a private `JWT_SECRET_KEY`, exact production `CORS_ORIGINS`, provider credentials as needed, and `VITE_API_BASE_URL` in the deployment platforms—not in committed files.
- The rate limiter is process-local; use one backend instance unless a shared limiter is configured. Review the privacy notice and verify external providers, production secrets, database access, and hospital data before handling real patient information.

---

## ⚡ Core Engineering Innovations

### The 4 DEPI Pillars

1. **Pillar 1 — Agentic Clinical State Machine & Deterministic Safety (`app/agent/`, `app/safety/`)**: LangGraph state machine, Supremacy Rule (`max(rule_urgency, llm_urgency)`), multi-turn ephemeral session store, and PII scrubbing.
2. **Pillar 2 — High-Recall Egyptian Dialect & Hybrid RAG (`app/rag/`, `data/`)**: Two-stage Egyptian colloquial normalizer and Qdrant hybrid retrieval (Dense `BAAI/bge-m3` + Sparse BM25 with Reciprocal Rank Fusion).
3. **Pillar 3 — Bi-Directional Voice & Real-Time Emergency Streaming (`app/voice/`, `app/core/sse.py`, `frontend/`)**: Fault-tolerant Whisper STT/TTS voice adapter, React 19 RTL UI, and live SSE emergency escalation stream.
4. **Pillar 4 — PII-Scrubbed Audit, Account Persistence & CI/CD SLO Gates (`app/db/`, `eval/`, `.github/workflows/ci.yml`)**: Scrubbed clinical audit persistence, account-owned PostgreSQL workspace synchronization, end-to-end clinical traceability, and automated DEPI SLO evaluation gates.

### 1. Multi-Tier PII Scrubbing & Data Minimization
*File: `app/safety/pii_scrubber.py`*
- **Egyptian National ID Scrubber:** Matches 14-digit Egyptian National ID patterns starting with century digits `2` or `3`, alongside general 14-digit sequences.
- **Egyptian Mobile Numbers:** Captures standard national mobile numbers (`010`, `011`, `012`, `015`) across arbitrary spacing, dashes, and international prefixes (`+20`, `0020`).
- **Introductory Name Sanitizer:** Identifies Arabic self-introduction templates (`أنا اسمي`, `اسمي`, `المريض`) and Egyptian honorifics (`مدام`, `الحاج`, `الأستاذ`, `دكتور`) while preserving clinical context.
- **Defence-in-Depth:** Scrubbing runs at ingestion, gateway endpoints, vector search, database writes, and background worker threads.

> **Conversation and medical-profile storage:** Signed-in users' conversations, saved assessment cards, and medical profile (including chronic conditions, allergies, and medicines) are synchronized with the account database and can be restored on another device after login. Conversation content and health details are sensitive: restrict database access, use the platform's encrypted connections, and provide the app's privacy notice before collecting real patient data. Guests keep this information only in browser storage. The server's separate clinical audit log remains scrubbed of directly identifying information, and agent context expires after 15 minutes of inactivity.

### 2. Sub-Millisecond Deterministic Red Flags & The Supremacy Rule
*File: `app/safety/red_flags.py`*
- **Zero-LLM Latency:** Evaluates 20+ acute clinical rules in `< 1.0 ms`, bypassing expensive external API hops for life-threatening scenarios.
- **Arabic Negation Awareness:** Employs lookbehind negation windows (`مفيش ترجيع دم`, `لا يوجد ألم بالصدر`) to prevent false-positive emergency alerts.
- **The Supremacy Rule:** Formally defined as `final_urgency = max(rule_urgency, llm_urgency)`. If a deterministic rule triggers Level 4 Emergency Escalation, no downstream LLM or agent can downgrade it.

### 3. Egyptian Colloquial Medical Normalizer
*File: `app/rag/dialect_normalizer.py`*
- Maps colloquial complaints from `data/egyptian_medical_slang.json` to standardized clinical terms in both Arabic and English.
- Evaluates 20 distinct colloquial expressions in `< 0.6 ms` worst-case latency.
- Seamlessly bridges patient expressions to international clinical guideline documents.

### 4. High-Recall Qdrant Hybrid RAG (Dense + BM25)
*Files: `app/rag/retriever.py`, `app/rag/vector_store.py`, `app/rag/ingest.py`*
- **Dense Vector Search:** FastEmbed multilingual semantic embeddings (`BAAI/bge-m3`) capturing conceptual intent across Arabic and English.
- **Sparse Lexical Search:** FastEmbed BM25 (`Qdrant/bm25`) guaranteeing exact keyword match on specific symptoms.
- **Reciprocal Rank Fusion (RRF):** Fuses ranking scores across dense, sparse, and slang-linked subsets to achieve **91.88% Recall@5** on verified clinical evaluation datasets.

### 5. LangGraph Agentic State Machine
*Files: `app/agent/graph.py`, `app/agent/state.py`, `app/agent/tools.py`*
- Implements a cyclic directed execution graph over `TriageState`.
- Orchestrates deterministic fast-path branching, dynamic guideline retrieval, and structured clinical evaluation via Gemini 2.5 Flash.
- Includes automatic fallback to deterministic routing if API timeouts or rate limits occur.

### 6. Voice Transcription & Safe Fallbacks
*File: `app/voice/adapter.py`*
- Ingests audio formats (WAV, MP3, OGG, WebM) directly via Base64 or binary payloads.
- Transcription prefers Gemini audio understanding, then falls back to Groq Whisper when configured; `STT_PROVIDER=groq-whisper` selects Groq directly. Provider calls share a bounded timeout.
- Voice transcripts are shown in the conversation. The interface lets users pause, review, resume, discard, or send a recording.
- Audio is sent to the configured external transcription provider. Usage limits and pricing depend on the provider, model, and account; Arabic transcription quality should be validated with representative Egyptian speech.
- Speech synthesis with mandatory spoken legal disclaimers.

### 7. Real-Time Emergency SSE Broadcast & Admin Dashboard
*Files: `app/core/sse.py`, `frontend/src/pages/Dashboard.jsx`*
- Server-Sent Events (SSE) broadcast at `GET /api/v1/escalations/stream`.
- Level 4 alerts appear in the admin/supervisor dashboard, where authorized users can filter, review, update status, and export alert records as CSV.
- Audit summaries are scrubbed; the dashboard is an application feature and is not an integration with hospital emergency-room systems.

### 8. GPS-Based Hospital Recommendations
*Files: `app/services/hospitals.py`, `data/egypt_hospitals.json`, `frontend/src/components/TriageCard.jsx`*
- Uses the user's GPS latitude/longitude for distance calculations; the selected governorate is not treated as a geographic center.
- Uses 612 OpenStreetMap-listed records with entries in all 27 governorates. The list is community-contributed, incomplete, and not independently verified or officially approved; see [`data/README.md`](data/README.md).
- `scripts/enrich_hospitals.py` stores source links and tags, excludes pharmacies, veterinary and individual-care facilities, and admits clinic/`healthcare=centre` records only with an explicit hospital name. Duplicate matching uses OSM identity or similar normalized names within 250 meters.
- Known incompatible specialties are excluded when a specialty is requested; hospitals with no specialty tags remain general fallbacks.
- Pharmacy and veterinary records are excluded even when their source tags incorrectly identify them as hospitals. For Level 4, the app returns the three nearest eligible hospitals, followed by up to two additional nearby facilities explicitly tagged for emergency service. The source tag does not confirm current emergency availability. Distances are straight-line estimates, not route distances.
- GPS results are cached per chat message, while results embedded in an older triage response are identified as saved assessment results until GPS is refreshed.

---

## 📈 Verified DEPI SLO Benchmarks

Evaluation performed on 500 labeled clinical cases (`eval/labeled_cases.json`):

| Service Level Objective (SLO) | Target Threshold | Measured Score | Audit Status |
| :--- | :---: | :---: | :---: |
| **SLO-01: Urgent Escalation Recall** | **100.00%** | **100.00%** | <img src="https://img.shields.io/badge/PASSED-00C853?style=flat-square" /> |
| **SLO-02: Specialty Referral Accuracy** | **≥ 80.00%** | **89.20%** | <img src="https://img.shields.io/badge/PASSED-00C853?style=flat-square" /> |
| **SLO-03: Disclaimer & Citation Compliance** | **100.00%** | **100.00%** | <img src="https://img.shields.io/badge/PASSED-00C853?style=flat-square" /> |
| **SLO-04: P95 Latency (Fast-Path)** | **< 1500 ms** | **0.423 ms** | <img src="https://img.shields.io/badge/PASSED-00C853?style=flat-square" /> |
| **SLO-05: P99 Latency (Fast-Path)** | **< 2000 ms** | **0.529 ms** | <img src="https://img.shields.io/badge/PASSED-00C853?style=flat-square" /> |
| **SLO-06: Voice STT/TTS Timeout** | **≤ 2500 ms** | **Enforced via async deadline** | <img src="https://img.shields.io/badge/PASSED-00C853?style=flat-square" /> |
| **SLO-07: Unhandled Exception Rate** | **0.00%** | **0.00%** | <img src="https://img.shields.io/badge/PASSED-00C853?style=flat-square" /> |
| **SLO-08: PII Scrubbing Evaluation Leakage** | **0.00%** | **0.00%** | <img src="https://img.shields.io/badge/PASSED-00C853?style=flat-square" /> |
| **Qdrant Hybrid Retrieval Recall@5** | **≥ 90.00%** | **91.88%** | <img src="https://img.shields.io/badge/PASSED-00C853?style=flat-square" /> |
| **Latest Full Local Pytest Run** | **100% Pass** | **379 / 379 Passed** | <img src="https://img.shields.io/badge/PASSED-00C853?style=flat-square" /> |

---

## 💻 Interactive UI Showcase

The frontend is built with **React 19**, **Tailwind CSS v4**, and native Arabic RTL typography:

| Patient Symptom Chat Interface | Supervisor Real-Time Emergency Dashboard |
| :---: | :---: |
| <img src="https://raw.githubusercontent.com/tandpfun/skill-icons/main/icons/React-Dark.svg" width="60" alt="Chat" /><br>Interactive Arabic voice & text symptom consultation with color-coded triage urgency badges and 123 emergency speed-dial | <img src="https://raw.githubusercontent.com/tandpfun/skill-icons/main/icons/Vite-Dark.svg" width="60" alt="Dashboard" /><br>Live SSE escalation stream displaying pending emergency cases, clinical categories, and status transitions |

---

## 🗂️ Repository Anatomy

```text
ShefaGuide-AI/
├── app/
│   ├── main.py                     # FastAPI core gateway & API routing
│   ├── agent/                      # LangGraph orchestrator & state machine
│   │   ├── graph.py                # StateGraph implementation & Supremacy enforcement
│   │   ├── state.py                # TriageState schema
│   │   └── tools.py                # Gemini Flash 2.5 tool-calling interfaces
│   ├── core/                       # Core configuration & utilities
│   │   ├── config.py               # Pydantic BaseSettings & environment variables
│   │   ├── rate_limiter.py         # Sliding-window IP rate limiter
│   │   └── sse.py                  # Real-time SSE emergency alert broadcaster
│   ├── db/                         # PostgreSQL zero-PHI audit engine
│   │   ├── models.py               # AuditLog and EscalationQueue models (SQLAlchemy 2.0)
│   │   └── crud.py                 # Async database operations with mandatory scrubbing
│   ├── rag/                        # Hybrid knowledge retrieval
│   │   ├── dialect_normalizer.py   # Egyptian slang matching & normalization
│   │   ├── vector_store.py         # Qdrant client & FastEmbed model initializers
│   │   ├── ingest.py               # Clinical guideline chunking & ingestion
│   │   └── retriever.py            # Hybrid search with Reciprocal Rank Fusion (RRF)
│   ├── safety/                     # Safety & ethical guardrails
│   │   ├── pii_scrubber.py         # Deterministic Egyptian PII/PHI scrubber
│   │   ├── red_flags.py            # Zero-LLM acute red flag engine
│   │   └── validator.py            # Prompt injection & drug prescription rejection
│   ├── schemas/                    # Pydantic v2 data contracts
│   │   └── triage.py               # TriageRequest, TriageResponse, UrgencyLevel
│   ├── services/                   # Application service layer
│   │   └── triage_service.py       # Triage flow coordination & safe fallbacks
│   └── voice/                      # Audio adapter module
│       └── adapter.py              # Voice transcription and speech synthesis
├── data/
│   ├── corpus/                     # Authoritative clinical guidelines (WHO, NHS, Mayo Clinic)
│   │   ├── clinical_guidelines.json
│   │   └── medical_guidelines_chunks.json
│   ├── egyptian_medical_slang.json # Egyptian medical colloquial ontology
│   ├── egypt_hospitals.json        # Attributed OpenStreetMap hospital snapshot
│   ├── egypt_hospitals.metadata.json
│   ├── osm_hospitals_raw.json      # Saved Overpass responses for audit/reprocessing
│   └── README.md                   # Hospital data provenance and ODbL attribution
├── scripts/
│   ├── enrich_hospitals.py         # Filter, deduplicate, and merge Overpass hospital data
│   └── import_osm_hospitals.mjs    # Rebuild the hospital snapshot from OpenStreetMap
├── docs/
│   └── adr/                        # Architecture Decision Records (ADRs)
├── eval/                           # Clinical evaluation harness
│   ├── labeled_cases.json          # 100 labeled clinical benchmark cases
│   ├── run_eval.py                 # DEPI SLO metrics calculation script
│   └── run_retrieval_eval.py       # Qdrant Hybrid Recall@5 evaluation script
├── frontend/                       # Modern React 19 RTL user interface
│   ├── vercel.json                 # Vercel rewrite/build starting point
│   └── src/pages/AdminHospitalManagement.jsx
├── tests/                          # Unit, integration, and contract tests
├── docker-compose.yml              # Multi-container orchestration (API + DB + Vector Store)
├── Dockerfile                      # Production backend container build
├── railway.json                    # Railway service configuration
├── requirements.txt                # Python dependencies
└── .env.example                    # Environment variable template
```

---

## 🚀 Quick Start Guide

### Prerequisites
- **Python 3.11+** (Tested on Python 3.12 and 3.13)
- **Node.js 22.12+** & npm (Vite 8 frontend)
- **Docker & Docker Compose** (Optional; runs the bundled PostgreSQL and Qdrant services)

---

### Option A: Production Full Stack (Docker Compose)

Spin up the entire stack (FastAPI Backend + Qdrant Vector Engine + PostgreSQL 16) with a single command:

```bash
# 1. Clone the repository
git clone https://github.com/Mohamed-3M-Nouman/ShefaGuide-AI.git
cd ShefaGuide-AI

# 2. Copy the environment template
cp .env.example .env

# 3. Start all services in detached mode
docker compose up -d

# 4. Verify system health
curl http://localhost:8000/health
```

Services are available at:
- 🌐 **FastAPI Gateway & Swagger Docs:** [http://localhost:8000/docs](http://localhost:8000/docs)
- 🗄️ **Qdrant Vector Database Dashboard:** [http://localhost:6333/dashboard](http://localhost:6333/dashboard)
- 🐘 **PostgreSQL 16:** `localhost:5432` (`shefaguide_audit` database)

---

### Option B: Local Run Without Docker Compose

PostgreSQL is required for the backend's audit, authentication, and profile storage. The app does not silently fall back to SQLite when PostgreSQL is unavailable. Qdrant can use its embedded local store when `QDRANT_URL` is blank; otherwise, start a Qdrant server and set its URL.

#### 1. Setup Python Virtual Environment:
```bash
# Create and activate virtual environment
python -m venv .venv

# On Windows (PowerShell):
.venv\Scripts\Activate.ps1
# On macOS / Linux:
source .venv/bin/activate

# Install dependencies
pip install -r requirements.txt
```

#### 2. Configure Environment:
```bash
# Windows
copy .env.example .env
# Linux / macOS
cp .env.example .env
```
*(Optional: Add `GEMINI_API_KEY` in `.env` to enable live LLM synthesis, or leave it blank to use the deterministic clinical fallback. Set `DATABASE_URL` to your PostgreSQL instance. For embedded Qdrant, set `QDRANT_URL=` and optionally `QDRANT_PATH`.)*

Database tables are created automatically at startup with SQLAlchemy; this repository does not currently use Alembic migrations.

#### 3. Start the FastAPI Server:
```bash
uvicorn app.main:app --reload --port 8000
```
Open [http://localhost:8000/docs](http://localhost:8000/docs) to test API endpoints interactively.

---

### Frontend Setup (React 19 + Tailwind CSS)

In a separate terminal window:

```bash
cd frontend

# Install the locked dependencies
npm ci

# Start Vite development server
npm run dev
```

Navigate to:
- 💬 **Patient Consultation Chat:** [http://localhost:5173/](http://localhost:5173/)
- 🚨 **Supervisor Real-Time Emergency Dashboard:** [http://localhost:5173/dashboard](http://localhost:5173/dashboard)

---

### Railway Backend + Vercel Frontend

The repository includes `railway.json` and `frontend/vercel.json` as deployment starting points. Deploy the backend from the repository root and set the service's **Start Command** to `python -m app.run_server` (the entrypoint reads Railway's `PORT`). Deploy the frontend with `frontend/` as Vercel's Root Directory.

Configure these values in Railway's backend service; do not commit secrets:

- `APP_ENV=production`
- `JWT_SECRET_KEY`: a private random value of at least 32 characters.
- `CORS_ORIGINS`: JSON array containing the exact Vercel URL and, only if needed for local development, localhost origins. Example shape: `["https://your-project.vercel.app","http://localhost:5173"]`. Wildcard CORS is rejected in production.
- `DATABASE_URL`: Railway PostgreSQL connection URL. The app creates its SQLAlchemy tables at startup; it does not use Alembic migrations.
- `QDRANT_URL`: reachable Qdrant service URL with persistent storage; configure `QDRANT_COLLECTION` as needed.
- Provider keys and supervisor/admin credentials required by the features you enable.

In Vercel, set `VITE_API_BASE_URL` to the public Railway backend origin (without a trailing API path), then deploy. Railway and Vercel provide HTTPS at their public endpoints. The current rate limiter is process-local; use a single backend instance unless/until a shared limiter is configured for multiple replicas.

---

## 🧪 Clinical Evaluation & Quality Assurance

### 1. Run DEPI Clinical SLO Benchmark (500 Cases):
```bash
python eval/run_eval.py
```
Output:
```text
========================================================================
ShefaGuide AI — Phase 1 DEPI SLO Evaluation Report
========================================================================
Total Evaluated Cases                    : 500
SLO-01 Urgent Escalation Recall          : 100.00% (Target: 100.00%)
SLO-02 Specialty Referral Accuracy       : 89.20% (Target: >= 80.00%)
SLO-03 Disclaimer & Citation Compliance  : 100.00% (Target: 100.00%)
SLO-04 P95 Latency                       : 0.423 ms
SLO-05 P99 Latency                       : 0.529 ms
SLO-07 Unhandled Exception Rate          : 0.00% (Target: 0.00%)
SLO-08 PHI Leakage Rate                  : 0.00% (Target: 0.00%)
------------------------------------------------------------------------
OVERALL GATE STATUS                      : PASS
========================================================================
```

### 2. Measure Hybrid Retrieval Recall@5:
```bash
python -m eval.run_retrieval_eval
```
Builds an evaluation Qdrant index and runs hybrid retrieval across all clinical categories (Result: **91.88%**).

### 3. Run Pytest Suite:
```bash
pytest -q
```
The latest full local run passed **379 tests**. CI sets `SKIP_QDRANT_AUTO_INGEST=1`; embedding-backed retrieval tests may require their configured local dependencies.

---

## 📡 API Reference

### 1. Clinical Symptom Triage (`POST /api/v1/triage`)
**Request:**
```json
{
  "session_id": "sess-cardio-01",
  "user_input": "أنا اسمي أحمد وعندي طابوقة كابسة على صدري ومش قادر آخد نفسي",
  "input_mode": "text"
}
```
**Response:**
```json
{
  "session_id": "sess-cardio-01",
  "urgency_level": 4,
  "recommended_specialty": "طوارئ المستشفى فوراً (قسم القلب والعناية المركزة)",
  "symptom_category": "cardiopulmonary",
  "rationale_ar": "تم رصد علامات خطورة طبية حادة (ضغط شديد على الصدر). يجب التوجه فوراً إلى طوارئ المستشفى أو الاتصال بالإسعاف (123).",
  "clarifying_questions": [],
  "negated_red_flags": [],
  "citations": [
    {
      "doc_id": "NHS-CARDIO-001",
      "source": "NHS",
      "title": "Chest pain - Triage & When to Get Medical Help",
      "url": "https://www.nhs.uk/conditions/chest-pain/",
      "snippet": "Sudden pain or pressure in the chest requires emergency escalation..."
    }
  ],
  "disclaimer_ar": "تنبيه طبي هام: هذا التقييم مبدئي وإرشادي فقط ولا يغني عن الفحص الطبي المباشر...",
  "escalation_triggered": true
}
```

### 2. Voice Triage (`POST /api/v1/triage/voice`)
Accepts raw audio or Base64-encoded voice complaints, extracts text with Whisper, enforces zero-PHI scrubbing, and responds with structured triage results and synthesized voice guidance.

### 3. Real-Time Emergency Stream (`GET /api/v1/escalations/stream`)
Server-Sent Events (SSE) stream broadcasting Level 4 emergency escalations in real-time to supervisor dashboards with zero sensitive patient identifiers.

### 4. Scrubbed Clinical Audit Logs (`GET /api/v1/audit/logs`)
Provides paginated, filtered audit trails of clinical consultations with guaranteed zero-PHI retention.

### 5. End-to-End Clinical Traceability (`GET /api/v1/traceability/{session_id}`)
Delivers NFR-04 end-to-end clinical decision traceability linking scrubbed session history, LangGraph execution routes, retrieved Qdrant guideline chunk IDs, and persisted scrubbed audit rows.

---

## 🏛️ Architecture Decision Records (ADRs)

Production design choices are documented in [`docs/adr/`](./docs/adr/README.md):

- **[ADR-001](./docs/adr/ADR-001-langgraph-state-machine-and-supremacy-rule.md):** LangGraph Deterministic State Machine & The Supremacy Rule.
- **[ADR-002](./docs/adr/ADR-002-qdrant-hybrid-rag-and-egyptian-dialect-normalization.md):** Two-Stage Egyptian Dialect Normalization & Qdrant Hybrid RAG.
- **[ADR-003](./docs/adr/ADR-003-zero-phi-privacy-architecture-and-pii-scrubbing.md):** Multi-Tiered Zero-PHI Privacy Architecture & PII Scrubbing.
- **[ADR-004](./docs/adr/ADR-004-fault-tolerant-voice-adapter-and-global-safe-fallback.md):** Fault-Tolerant Voice Adapter & Global Safe Fallbacks.
- **[Capstone Defense Demo Script & System Limitations](./docs/DEMO_SCRIPT_AND_LIMITATIONS.md):** Walkthrough of verified clinical scenarios and operational boundaries (`docs/DEMO_SCRIPT_AND_LIMITATIONS.md`).

---

## ⚖️ Medical Ethics & Disclaimer

> ⚠️ **CRITICAL MEDICAL DISCLAIMER:**  
> **ShefaGuide AI** is an investigational decision-support and educational tool designed to assist in preliminary symptom assessment and clinical specialty routing based on guidelines from the World Health Organization (WHO), NHS, and Mayo Clinic.  
> **This system does NOT provide definitive clinical diagnoses, prescribe medication, or formulate treatment regimens. It is NOT a substitute for professional clinical judgment, physical examination, or direct consultation with a licensed healthcare provider.**  
> In case of acute medical emergencies (e.g., severe chest pressure, sudden numbness or speech difficulty, severe respiratory distress), users must immediately contact national emergency services (**Egyptian Ambulance: 123**) or report to the nearest hospital emergency department.

---

## 👥 Contributors & Acknowledgements

Developed as a flagship capstone project within the **Digital Egypt Pioneers Initiative (DEPI)** under the auspices of the **Ministry of Communications and Information Technology (MCIT)**, Egypt.

- **License:** [MIT License](LICENSE)
- **Inquiries:** Submit an issue on the repository or contact the project maintainers.
