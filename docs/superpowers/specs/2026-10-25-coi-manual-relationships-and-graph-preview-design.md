# COI Manual Relationships and Graph Preview

## Intent

Allow a user to add an explicitly supplied relationship to the existing Neo4j graph from the independent COI workspace, then inspect a bounded graph view around the entered parties. Contract submission must never create graph entities or relationships automatically.

## Goals

- Add only the entities and one relationship explicitly entered by the user.
- Preserve all existing graph facts; do not call the replacement-style document ingestion writer.
- Offer existing relationship types grouped by their configured severity.
- Support a custom relationship type with an explicit LOW, MEDIUM, or HIGH severity.
- Record evidence/source text and keep manual relationships unverified by default.
- Display a bounded graph preview in the COI page using server-returned nodes and edges.

## Non-goals

- No contract-to-graph extraction.
- No automatic relationship inference.
- No direct browser connection to Neo4j Bolt or embedded Neo4j Browser credentials.
- No replacement or deletion of existing graph documents/relationships.

## Approaches

### Manual relationship writes

1. Dedicated transactional endpoint (selected): add/merge one edge and its endpoint entities while preserving existing facts.
2. Synthetic document ingestion: rejected because it pollutes the graph with fake source/clause records and has replacement semantics.

### Graph display

1. Bounded backend graph endpoint plus client-side SVG rendering (selected): keeps Neo4j private, works in the current plain JavaScript UI, and allows node/edge limits.
2. Embedded Neo4j Browser: rejected because it exposes an operational database UI and requires separate authentication/CORS handling.

## UI behavior

The COI form gains an optional “Add relationship” section. It contains source entity, target entity, relationship type, custom type/severity controls, evidence/source note, and an explicit “Add to graph” action. The existing “Run COI analysis” action remains separate.

The relationship dropdown presents trigger types with their configured severity (for example, `LITIGATING_AGAINST — HIGH`) followed by neutral bridge/entity relationship types. Selecting Custom reveals a type field and severity selector. Manual writes show a success/error message and do not automatically run a contract analysis.

After a COI search, a “Graph view” section requests a bounded neighborhood for the entered parties and renders entities as nodes and relationships as labeled edges. The UI also shows when the graph is empty, an entity is unresolved, or the result was truncated by server limits.

## API and data decisions

- `POST /api/tools/relationships`: accepts source, target, relationship type, optional custom severity, evidence, and verified flag (default false).
- `GET/POST /api/tools/graph`: resolves entered names and returns bounded nodes/edges with relationship type, severity, verification, and evidence metadata.
- Manual edges use a stable manual source identifier and are merged by endpoint/type/source identity; existing edges are never deleted.
- Existing trigger severity remains authoritative for built-in trigger types. Custom relationships must carry an explicit severity.
- Graph preview limits expansion, node count, edge count, and query time.

## Constraints and safeguards

- Validate entity names, relationship vocabulary, custom severity, and evidence length at the API boundary.
- Keep Neo4j credentials and Bolt access server-side.
- Mark manually added relationships unverified by default and retain human-review messaging.
- Continue treating graph absence as “No path found” with `conflict_flag=0`; this is a modeling input, not legal clearance.

## Open implementation calls

- Whether the user should be allowed to set `verified=true` in the UI, or whether verification must remain an administrative/backend action.
- Whether graph preview should show only paths involving the two entered parties or include all entered additional entities within the bounded neighborhood.
