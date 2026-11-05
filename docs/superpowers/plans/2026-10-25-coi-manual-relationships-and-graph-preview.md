# COI Manual Relationships and Graph Preview Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Let users explicitly add one COI relationship and view a bounded Neo4j graph preview without ingesting contracts or replacing existing graph data.

**Architecture:** Add additive graph operations to `GraphManager`, expose validated FastAPI routes, and extend the existing plain-JavaScript COI tool page. Manual writes use explicit entity/type/evidence fields; graph preview returns bounded nodes and edges for client-side SVG rendering.

**Tech Stack:** Python 3.11+, FastAPI, Pydantic, Neo4j driver, plain HTML/CSS/JavaScript, SVG.

**Spec:** `docs/superpowers/specs/2026-10-25-coi-manual-relationships-and-graph-preview-design.md`

## Global Constraints

- Never infer or ingest relationships from submitted contracts.
- Preserve existing graph facts; never use replacement-style document ingestion for a manual edge.
- Keep Neo4j credentials and Bolt access server-side.
- Manual relationships are unverified by default and retain evidence/source metadata.
- Bound graph expansion, node count, edge count, and query time.

## Review Focus

- Duplicate manual relationship: merge/update the same explicit edge without deleting unrelated edges.
- Invalid/custom relationship type or missing custom severity: reject with a clear 422 response.
- Unknown entities: create only the explicitly entered endpoint entities, then make them searchable.
- Graph query limits and empty results: return a bounded, renderable response rather than hanging.
- API/database failure: surface a safe error and leave the existing graph unchanged.

### Task 1: Additive Neo4j graph operations

**Files:**
- Modify: `agents/coi/graph_manager.py`
- Modify: `agents/coi/domain.py`
- Test: `agents/coi/tests/test_graph_manager_manual.py`

**Interfaces:**
- Produce `GraphManager.add_relationship(source, target, relationship_type, severity, evidence, verified=False) -> dict`.
- Produce `GraphManager.neighborhood(names, max_hops=2, max_nodes=100, max_edges=200) -> dict`.

- [ ] Add failing tests for additive writes, custom severity, duplicate merge, and bounded neighborhood output using a fake transaction/graph double.
- [ ] Implement endpoint entity MERGE plus relationship MERGE without deleting existing records; validate endpoint distinctness, relationship vocabulary, severity, and evidence length.
- [ ] Implement bounded neighborhood query returning `{nodes, edges, unresolved_entities, truncated}` with relationship severity and verification metadata.
- [ ] Run the focused COI graph tests.

### Task 2: FastAPI validation and routes

**Files:**
- Modify: `backend/app.py`
- Test: `backend/tests/test_coi_manual_routes.py`

**Interfaces:**
- Add `POST /api/tools/relationships` for explicit manual writes.
- Add `POST /api/tools/graph` for bounded graph preview.

- [ ] Add Pydantic request models and validation for built-in/custom relationship types, LOW/MEDIUM/HIGH severity, evidence, and limits.
- [ ] Implement routes using the shared graph connection lifecycle and safe error responses.
- [ ] Add route tests with monkeypatched graph operations covering valid writes, validation failures, and graph preview response shape.
- [ ] Run route tests and compile `backend/app.py`.

### Task 3: COI form controls and graph preview

**Files:**
- Modify: `web/conflicts.html`
- Modify: `web/app.js`
- Modify: `web/atelier.css`

**Interfaces:**
- Submit relationship writes independently from “Run COI analysis”.
- Render graph preview nodes/edges and bounded/truncated/unresolved notices.

- [ ] Add an optional “Add relationship” form with source, target, built-in relationship dropdown grouped by severity, Custom controls, evidence, and Add button.
- [ ] Add JavaScript request handlers for relationship creation and graph preview; do not attach either action to contract ingestion.
- [ ] Render the graph as accessible SVG with labelled nodes/edges, empty/error states, and a refresh action.
- [ ] Style controls and graph responsively within the existing COI workspace.
- [ ] Run `node --check web/app.js` and inspect the COI page manually.

### Task 4: Documentation and verification

**Files:**
- Modify: `agents/coi/README.md`
- Modify: `AGENTS.md`

- [ ] Document the manual endpoints, explicit-write behavior, severity rules, and graph preview limits without exposing credentials.
- [ ] Run `git diff --check`, focused Python tests, Python compilation, and JavaScript syntax checks.
- [ ] Verify an explicit relationship is visible in the graph preview and that submitting a contract alone does not create a graph relationship.
