# LexGuard agent guide

This file is the operating map for AI coding agents working in this repository. It is based on the source currently present in the repository. Treat implementation as authoritative when it differs from README files or older design notes.

## 1. Purpose and verified stack

LexGuard is a local contract-review application. It accepts PDF, DOCX, or TXT text, splits the text into clauses, and runs four independent specialist signals:

- **CR**: clause risk classification with a fine-tuned LegalBERT-style PyTorch model, Indian Contract Act retrieval, and optional clause-level local LLM explanation.
- **CL**: confidentiality and leakage detection using deterministic patterns, labelled PII detectors, business-secret detectors, and optional spaCy NER.
- **COI**: bounded conflict-of-interest graph search over Neo4j. It searches existing graph facts; it does not infer or write relationships from the submitted contract.
- **LE**: litigation-exposure probability from a persisted scikit-learn/joblib model and seven contract features plus clause deviation and the COI conflict flag.

Runtime is Python 3.11+ in the LE package metadata; the working environment uses a repository `.venv`. The web API is FastAPI served by Uvicorn. The UI is plain HTML, CSS, and browser JavaScript; there is no Node build or React application. Neo4j Community 5.26 is supplied by `agents/coi/compose.yaml`. Requests to a local Ollama or OpenAI-compatible HTTP server provide the CR explanation layer. The repository also contains PyTorch, Transformers, sentence-transformers, pandas, NumPy, SciPy, scikit-learn, SHAP, spaCy, pypdf, python-docx, pdfplumber, ReportLab, Pydantic, and Neo4j dependencies.

## 2. Repository map

```text
backend/
  app.py                 FastAPI app, routes, lifespan, validation, static pages
  jobs.py                Single-worker in-memory job queue and SSE event history
agents/
  contract_coordinator.py Integrated CR/CL/COI/LE orchestration and CLI
  cr/                    Clause-risk model, RAG, reports, training/evaluation
  cl/                    Confidentiality leakage detectors and schemas
  coi/                   Neo4j graph model, search, seed/demo fixtures
  le/                    Litigation model, feature extraction, SHAP explanation
  README.md              Agent-focused operational notes
ingestion_pipeline/
  document_input.py      In-memory PDF/DOCX/TXT extraction used by coordinator
  ldi/                   Standalone extraction, clause, embedding, search API
llm/
  local_llm.py           Clause-level grounded LLM client and JSON normalization
web/
  *.html                 Static pages
  app.js                 Shared browser behavior and result rendering
  styles.css             Base UI styles
  atelier.css            Current UI refinements and controls
contracts/
  demo_contract.pdf      Checked-in demo input; uploads are ignored
docs/superpowers/
  plans/ and specs/      Historical implementation plans and design decisions
requirements-agents.txt Combined runtime dependency list
README.md               User-facing setup and run notes (partly stale; verify code)
AGENTS.md               This guide
```

Generated or local-only material includes `.venv/`, `tmp/`, `contracts/uploads/`, `agents/cr/checkpoints/`, `agents/cr/outputs/`, `.env`, caches, and model/runtime files. Do not add these to commits. The repository also contains large CSV training data, notebooks, and a checked-in LE joblib model; these are source/model inputs rather than web build artifacts.

## 3. Architecture and dependency direction

```mermaid
flowchart TD
  Browser[Static browser UI] -->|HTTP + SSE| FastAPI[backend/app.py]
  CLI[agents.cr.analyze_contract CLI] --> Coordinator[agents/contract_coordinator.py]
  FastAPI --> Jobs[ContractJobManager]
  Jobs --> Coordinator
  Coordinator --> Input[ingestion_pipeline.document_input]
  Input --> Split[ldi.chunking.clause_splitter]
  Coordinator --> CR[CR LegalBERT + RAG + LocalLegalLLM]
  Coordinator --> CL[CL detector aggregate]
  Coordinator --> COI[COI Neo4j graph search]
  Coordinator --> LE[LE joblib model]
  COI --> Neo4j[(Neo4j)]
  CR --> India[(Indian Contract Act corpus/embeddings)]
  CR --> LLM[Ollama/OpenAI-compatible server]
  CL --> NER[spaCy optional model]
  Coordinator --> Reports[JSON + PDF in agents/cr/outputs]
```

The normal import direction is UI/API -> job manager -> coordinator -> specialist packages. The coordinator is the integration seam. Specialist agents can also be called directly through their own modules or the `/api/tools/*` routes. The standalone `ingestion_pipeline/ldi/app/main.py` is a separate FastAPI app for extraction, chunking, embedding, search, and indexed-document CL routes; the main app imports its lower-level functions, not the standalone app object.

There is intentionally no contract-wide synthesis LLM. Only each CR clause, its LegalBERT result, and retrieved Indian-law passages are sent to `LocalLegalLLM`. CL, COI, and LE results remain separate in the final result.

## 4. Application entry points and startup

### Browser backend

Run from the repository root:

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.app:app --host 127.0.0.1 --port 8000
```

`backend.app.lifespan` calls `load_contract_runtime()` once. That function attempts to load the CR checkpoint, LegalBERT/RAG components, and `LocalLegalLLM`; the resulting `ContractAnalysisRuntime` is installed in `ContractJobManager` and reused by jobs. Startup can be slow because LegalBERT and embeddings are loaded into memory. A missing checkpoint, RAG failure, or LLM connectivity failure is represented as degraded/unavailable state rather than necessarily preventing CL, COI, or LE.

Open `http://127.0.0.1:8000`. The backend serves the files in `web/` through `/static` and maps page paths in `PAGES` in `backend/app.py`.

### CLI

```powershell
.\.venv\Scripts\python.exe -m agents.cr.analyze_contract
```

The CLI is implemented by `agents.cr.analyze_contract.main()` and ultimately calls `agents.contract_coordinator.run_cli()`. It keeps terminal progress output and prompts for a contract path, COI parties, optional additional entities, and LE fields. It writes JSON/PDF reports under `agents/cr/outputs/`.

### Neo4j

Create a private `.env` with `NEO4J_PASSWORD` and start the graph:

```powershell
docker compose --env-file .env -f agents/coi/compose.yaml up -d
```

The Compose file publishes Neo4j Browser on `127.0.0.1:7474` and Bolt on `127.0.0.1:7687`, persists named volumes, and uses `NEO4J_AUTH`. Existing data volumes retain their original password. The current local `.env` is private and must never be copied into documentation or commits.

The synthetic fixture command is:

```powershell
.\.venv\Scripts\python.exe -m agents.coi.demo
```

It writes explicitly synthetic graph entities and relationships, including the Asterion/Blackthorn demo fixture. Do not use synthetic relationships as real legal evidence.

## 5. Main API contract

Routes are defined in `backend/app.py`.

| Method and path | Behavior |
|---|---|
| `GET /api/health` | Returns `{status: "ok", service: "lexguard-local"}`. |
| `GET /api/status` | Reports `cr`, `cl`, `coi`, and `le` readiness. CR can be `missing_model` or `degraded`; COI tests Bolt connectivity. |
| `POST /api/contracts` | Multipart PDF/DOCX/TXT upload plus party and LE form fields. Validates extension, 5 MiB limit, ranges, and max 13 additional entities; stores a UUID filename and returns `202 {job_id,status}`. |
| `POST /api/contracts/text` | JSON `TextContract`; validates 40–120,000 characters, stores pasted text, and queues a job. |
| `GET /api/jobs/{job_id}` | Returns in-memory job state, latest progress, final result, or error. |
| `GET /api/jobs/{job_id}/events` | Server-Sent Events replaying progress from `Last-Event-ID`; sends keep-alives while running. |
| `GET /api/jobs/{job_id}/reports/{json|pdf}` | Serves only a completed report whose resolved path is inside `OUTPUT_DIR`. |
| `POST /api/extract` | Extract-only preview for PDF/DOCX/TXT, limited to 5 MiB. |
| `POST /api/tools/conflicts` | COI-only graph lookup from `Parties`. |
| `POST /api/tools/litigation` | COI lookup followed by LE when all required features and a known conflict flag exist. |
| `POST /api/tools/clauses` | Splits text and runs CR/RAG/LLM; removes raw clause text from returned rows. |
| `POST /api/tools/confidentiality` | Splits text and runs direct CL analysis. Current endpoint returns CL finding values directly. |

`operator_input()` validates the LE feature names and numeric ranges from `LE_FEATURES`, including deal size 50,000–5,000,000, jurisdiction risk 1–10, governing-law clarity 1–5, binary features 0–1, and clause deviation 0–1. It converts additional entities from comma/semicolon/newline text and caps them at 13.

## 6. End-to-end contract workflow

```mermaid
sequenceDiagram
  participant B as Browser/CLI
  participant A as backend.app
  participant J as ContractJobManager
  participant C as contract_coordinator
  participant S as Splitter
  participant R as CR/RAG/LLM
  participant X as CL/COI/LE
  participant O as JSON/PDF outputs
  B->>A: upload or text + operator inputs
  A->>J: enqueue job
  J->>C: analyze_contract(path, inputs, runtime, callback)
  C->>S: extract_text then split_clauses
  loop each non-empty clause
    C->>R: LegalBERT prediction
    C->>R: Indian-law retrieval
    C->>R: clause + CR + retrieved law to local LLM
  end
  C->>X: CL detectors, COI graph search, conditional LE
  C->>O: save JSON and generate PDF
  J-->>B: progress SSE and final result
```

`analyze_contract()` in `agents/contract_coordinator.py` extracts the uploaded bytes through `extract_text()`, calls `split_clauses()`, assigns a content-hash-based document ID, runs CR, CL, COI, and LE, then generates the report. Progress is printed to the terminal and also passed to the job manager callback. `ContractJobManager` uses a `ThreadPoolExecutor(max_workers=1)`, so model-heavy analyses are serialized and job state is in memory only.

CR is clause-by-clause. `_run_cr()` calls `predict_hybrid()`, RAG retrieval, and `LocalLegalLLM.analyze()` for each clause. LLM JSON is normalized and cited sections are restricted to retrieved section IDs. If a model or LLM step fails, that clause receives an incomplete/unavailable status and fallback analysis fields.

CL calls `ConfidentialityLeakageAgent.analyze(..., clauses=clauses)`. It runs Regex, PII, sensitive-personal, confidential-business, and NER detectors, classifies/deduplicates findings, and calculates a bounded score. The current coordinator preserves direct CL findings; `_mask_tree()` is still used for shared CR/COI/LE evidence. The specialist endpoint no longer masks the CL report.

COI calls `ConflictOfInterestAgent.run()` with client, counterparty, and additional entities. It resolves names against existing `COIEntity` nodes and explores traversable relationship paths up to three hops with expansion, neighbor, finding, entity, and timeout limits. Trigger relationships map to LOW (`SHARED_DIRECTOR`), MEDIUM (`DISPUTE_WITH`, `COMPETES_WITH`), or HIGH (`LITIGATING_AGAINST`). Unknown parties do not produce a valid conflict flag.

LE runs only when COI is complete with a known `conflict_flag` and all model features are present. `_run_le()` maps operator values and graph conflict into `LexState`, invokes `LitigationExposureAgent.predict_with_explanation()`, and returns probability, risk level, features, SHAP contributions, and model fingerprint. Missing inputs cause LE to be skipped rather than guessed.

## 7. Specialist details

### CR and RAG

Important modules:

- `agents/cr/models/inference.py`: `ContractRiskPredictor`, checkpoint loading, sliding-window inference, class scores, and hybrid/rule resolution.
- `agents/cr/models/sliding_legalbert.py`: PyTorch sliding-window model.
- `agents/cr/processing/risk_resolver.py` and `risk_validator.py`: deterministic risk rules and reconciliation of the internal `Seed`/baseline class with explicit risks.
- `agents/cr/processing/clause_segmenter.py` and `document_processor.py`: legacy/direct CR document helpers.
- `agents/cr/rag/legal_rag.py`, `embeddings.py`, `knowledge_loader.py`, `retriever.py`, `reranker.py`: Indian Contract Act corpus loading, embedding, retrieval, and reranking.
- `agents/cr/reporting/clause_report.py` and `document_report.py`: standalone and integrated PDF reporting.

Checkpoint lookup is implemented by the CR configuration/runtime; repository documentation references `checkpoints\best_model.pt` and `agents\cr\checkpoints\best_model.pt`. Those directories are ignored and may be absent. Training/evaluation data are under `agents/cr/data/`; training uses `agents/cr/train.py` and evaluation uses `evaluate.py`. Do not treat LegalBERT scores as calibrated probabilities or legal conclusions.

`llm/local_llm.py` defaults to Ollama at `http://localhost:11434` with model `qwen2.5:1.5b` and API style `ollama`. Set `LEXGUARD_LLM_API_STYLE=openai_compatible` plus a `/v1` base URL for an OpenAI-compatible server. `check_connection()` probes `/api/tags` or `/v1/models`; `analyze()` posts a strict JSON prompt with a 180-second request timeout. It does not retrieve law itself.

### CL

`agents/cl/confidentiality_leakage/agent.py` aggregates detectors. `classifier.py` assigns explicit sensitivity classes: CRITICAL, HIGH, MEDIUM, LOW, or CONTEXT_DEPENDENT. Structured findings replace overlapping NER findings where appropriate, while distinct structured overlaps remain. `scorer.py` uses saturating weighted components and maps the 0–100 score to LOW/MEDIUM/HIGH/CRITICAL. `masker.py` remains available for shared-evidence redaction but is not used for the current direct CL report response.

### COI and Neo4j model

`LexGraph` creates unique constraints for `COIEntity.key`, `COISource.doc_id`, and `COIClause.key`. A source contains clauses; clauses connect to entities through `EXTRACTED_FROM`; graph facts are `COI_RELATES_TO` relationships with type, evidence, verification, and optional validity dates. Entity matching stores both normalized exact keys and punctuation-insensitive match keys. `replace_document()` validates endpoints and relationship vocabulary before one transactional replacement.

`ConflictOfInterestAgent` is bounded and evidence-preserving. It catches graph/query failures as `unavailable`, unresolved names as `unknown`/`incomplete`, and search-limit exhaustion as `incomplete`. When a party is not present in the graph and no conflict path is found, the report remains `unknown` for human review but serializes an explicit `conflict_flag=0`; LE may consume that known zero. Query failures, search limits, and unverified conflict findings do not produce a zero flag.

The independent COI workspace can explicitly add one relationship through `POST /api/tools/relationships` and request a bounded neighborhood through `POST /api/tools/graph`. These are additive operations and never ingest submitted contract text into Neo4j. Manual relationships use the `MANUAL_UI` source key and are unverified by default.

### LE

`agents/le/agent/litigation_agent.py` loads and caches `litigation_model.joblib` by path fingerprint and reads feature order from `feature_names.json`. Required feature ranges are enforced in `_validate()`. Probability interpretation is `<0.30 Low`, `<0.60 Medium`, otherwise High. `explainability.py` uses `shap.TreeExplainer`; `model_trainer.py` and `data_generator.py` are training utilities, not request-time code.

## 8. Ingestion Pipeline 2

`ingestion_pipeline/document_input.py` is the coordinator’s simple in-memory extractor and supports `.txt`, `.pdf`, and `.docx`, with file/text size limits and extraction errors. The richer LDI package in `ingestion_pipeline/ldi/` has separate loaders, clause grammar/post-processing, table extraction, embeddings, Chroma-backed vector storage, search, and explainability.

The standalone `ingestion_pipeline/ldi/app/main.py` exposes `/ingest/`, `/chunk/`, `/ingest-multi/`, `/chunk-multi/`, `/embed-multi/`, `/search/`, plus the CL router. It uses temporary uploaded files, extracts PDF/DOCX text and tables, calls `split_clauses()`, and optionally persists embeddings through `embed_and_store()`. The integrated coordinator does not start this standalone service; it imports the splitter/extractor directly.

Clause splitting is implemented by `ingestion_pipeline/ldi/chunking/clause_splitter.py`, with grammar helpers and post-processing for preambles, headings, short siblings, child clauses, large chunks, and tables. Changes here affect CR, CL, and every integrated workflow.

## 9. Configuration and environment

The checked-in dependency manifest is `requirements-agents.txt`. `.env` is ignored and currently contains local credentials; never print or document its values. The repository references a `.env.example` in README instructions, but no `.env.example` is currently present; setup instructions should therefore create `.env` manually from the variable names in code/Compose.

Important variables:

- `NEO4J_URI`, `NEO4J_USER`, `NEO4J_PASSWORD`, `NEO4J_DATABASE`, `COI_QUERY_TIMEOUT`.
- `LEXGUARD_LLM_MODEL`, `LEXGUARD_LLM_BASE_URL`, `LEXGUARD_LLM_API_STYLE`, optional `LEXGUARD_LLM_API_KEY`.
- `SPACY_MODEL` is documented, but `NERDetector` currently calls `spacy.load("en_core_web_sm")` directly; verify before relying on the variable.
- `LLM_TIMEOUT` appears in local environment/docs, while `LocalLegalLLM.analyze()` currently uses a literal 180-second request timeout.

Never commit credentials, API keys, uploaded contracts, generated reports, checkpoints, or local graph data. Keep the app bound to localhost unless the security model is deliberately redesigned; there is no authentication or authorization layer.

## 10. Tests and verification

Test locations:

- `agents/cr/test_*.py`: clause segmentation, collate, dataset, model behavior.
- `agents/le/tests/test_agent.py`: high/low predictions, range/missing-input validation.
- `agents/le/tests/test_coi_integration.py`: COI flag handoff into LE.
- `agents/coi/tests/test_conflict_agent.py`: graph search behavior with test doubles.
- `ingestion_pipeline/ldi/tests/test_chunk_quality.py`: PDF chunk quality.
- `ingestion_pipeline/ldi/tests/test_confidentiality_leakage_agent.py`: detector policies, overlap handling, sensitivity and scoring.
- `ingestion_pipeline/ldi/tests/test_confidentiality_document_resolution.py`: indexed-document resolution.

Run the available Python test suite from the root after dependencies are installed:

```powershell
.\.venv\Scripts\python.exe -m pytest
```

The COI end-to-end test requires a disposable Neo4j server and `COI_TEST_NEO4J=1`; do not run it against a valuable graph. A useful static check is:

```powershell
.\.venv\Scripts\python.exe -m py_compile backend/app.py backend/jobs.py agents/contract_coordinator.py
node --check web/app.js
git diff --check
```

The repository currently has no configured formatter, linter, migration runner, or CI workflow visible in the inspected file list. Do not claim tests passed unless the command actually completes. Model warm-up and external Ollama/Neo4j availability make full integration tests environment-dependent.

Verified on 2026-10-25: running `.\\.venv\\Scripts\\python.exe -m pytest` from the repository root collected 52 tests but stopped during collection with 12 errors. COI tests import an uninstalled/top-level `coi` package; LE tests import an uninstalled/top-level `le`/`coordinator` package; several CR tests and `quick_test.py` use relative paths such as `data/train.csv` and `sample_contracts/contract.pdf` that are not valid from the repository root. This is a test-layout/configuration problem observed in the current tree, not a passing test run. Run specialist tests from their expected package roots only after checking import paths and fixtures.

## 11. Security, reliability, and technical debt

- No authentication, authorization, CSRF protection, rate limiting, or multi-user isolation is implemented. Keep binding to localhost.
- Contract text is deliberately omitted from some exports and progress messages. Preserve this boundary when changing logging or report generation.
- Current direct CL reports expose detector values. Treat those values as contract-sensitive and avoid adding them to logs or unrelated agent evidence.
- Job state is process-memory only; restarting the backend loses job IDs and SSE history, although saved files remain.
- The executor is single-worker to avoid concurrent model memory pressure. Do not increase concurrency without measuring model/RAM behavior.
- `get_graph()` caches one Neo4j driver; call `close_graph()` during explicit shutdown/testing.
- CR, NER, embeddings, and local LLM startup are expensive and may fail independently. Preserve partial statuses and human-review flags.
- README/design documents contain historical statements that may not match current code, notably masking behavior and the absent `.env.example`. Verify source before copying guidance.
- There are ignored local folders and sample documents in the worktree. Preserve them; do not clean them with broad delete/reset commands.

## 12. Common changes and affected files

| Change | Primary files | Regression surface |
|---|---|---|
| Add/alter API route | `backend/app.py`, `backend/jobs.py`, `web/app.js` or relevant HTML | validation, SSE, job lifecycle, static rendering |
| Change integrated agent order/data | `agents/contract_coordinator.py` | JSON/PDF schema, LE prerequisites, masking, progress |
| Change clause boundaries | `ingestion_pipeline/ldi/chunking/*` | CR, CL, LLM call count, clause IDs, reports |
| Change CR labels/rules | `agents/cr/models/*`, `processing/*`, `llm/local_llm.py` | checkpoint compatibility, RAG citations, agreement flags |
| Change law retrieval | `agents/cr/rag/*`, `knowledge_base/*` | startup time, retrieval relevance, LLM grounding |
| Add CL detector/policy | `agents/cl/confidentiality_leakage/detectors/*`, `classifier.py`, `scorer.py` | overlap deduplication, sensitivity counts, direct values |
| Change COI graph schema/search | `agents/coi/domain.py`, `graph_manager.py`, `conflict_agent.py` | seeded graph, path limits, LE conflict flag |
| Change LE features/model | `agents/le/agent/litigation_agent.py`, `feature_names.json`, model artifact | feature order, range checks, SHAP, coordinator mapping |
| Change PDF output | `agents/cr/reporting/*`, coordinator report assembly | output paths, data redaction, rendering |

## 13. Instructions for future coding agents

1. Read this file and the relevant specialist README before editing.
2. Inspect actual call sites and current JSON/API shapes; do not rely on historical design notes alone.
3. Keep CR, CL, COI, and LE as independent signals unless the user explicitly requests an interface change. There is no final synthesis call.
4. Preserve clause IDs, progress events, status/error fields, human-review flags, and report path confinement.
5. Do not send CL/COI/LE output to `LocalLegalLLM`; only CR clause text, CR signal, and retrieved law belong in its prompt.
6. Treat Neo4j graph facts as external evidence. Never infer that a submitted contract relationship was written to the graph.
7. Keep secrets and contract text out of logs, commits, screenshots, and documentation. Do not expose `.env` values.
8. Make small changes, then run targeted syntax/tests. For UI changes, run `node --check web/app.js` and inspect responsive behavior manually.
9. Before claiming completion, verify the exact endpoint/CLI path changed, restart the backend when startup-loaded code changed, and confirm `/api/status` if relevant.
10. Do not delete, reset, rename, or overwrite user files without explicit scope. Avoid staging ignored uploads, outputs, checkpoints, archives, or local fixtures.

## 14. Inspection limits and unresolved questions

This reconnaissance inspected all tracked source/document paths listed by `rg --files`, the primary manifests, backend, coordinator, specialist entry points, ingestion modules, UI assets, Compose configuration, tests, and design documentation. Large generated/model artifacts, notebook internals, every individual detector pattern, and every training-data row were not expanded line-by-line because they do not change the runtime architecture. No CI workflow or formatter configuration was found in the inspected tree.

Open questions for future work are implementation questions, not assumptions: whether the stale README should be updated to match current direct CL value exposure; whether a safe `.env.example` should be added; whether `SPACY_MODEL` and `LLM_TIMEOUT` should be wired into code; and whether the standalone LDI FastAPI app is still intended for deployment or only retained as a library/test surface.
