# Applied Science — Stage 3 Integration Guide

## 1. Purpose and scope

Stage 3 makes the existing Applied Science Markdown library and the [Scientific Reflection Contract](scientific_reflection_contract.md) available through the existing LifeLog MCP server. ChatGPT remains the analytical subject: it chooses the task, relevant sources, data retrieval, method and response. LifeLog MCP stores and returns bounded, authorized data; it does not infer psychological meaning or run an analysis engine.

This integration adds static MCP resources, one MCP prompt, and read-only catalog tools for MCP clients that expose tools but do not expose resources or prompts directly. It does not add a database table, service, agent, model provider, embedding workflow, background process or automatic scan of a user's history.

## 2. Integration architecture

```text
ChatGPT / MCP client
  ├─ reads static Applied Science resources directly, or through catalog tools
  │    ├─ methodology index, standards, contract
  │    └─ one selected methodology document
  ├─ renders prompt: scientific_reflection directly, or through a catalog tool
  │    └─ chooses scope, consent, data and method
  └─ calls existing owned-data tools only when needed
       └─ LifeLog MCP → ownership-scoped services/repositories → PostgreSQL
```

The resource and prompt registrations are imported at startup from `app/main.py`. The current server is FastMCP from the `mcp` package (1.28.1 at implementation time) using streamable HTTP. Resources are static repository files and contain no user data; all user data continues to flow only through existing MCP tools.

## 3. MCP resources

| URI | Content | Access and safety |
|---|---|---|
| `lifelog://applied-science/readme` | library purpose and status | static Markdown; no user data |
| `lifelog://applied-science/methodology-index` | all 31 methodologies and A/B/C levels | start here to choose a method |
| `lifelog://applied-science/scientific-standards` | evidence, uncertainty and privacy rules | required for reflection |
| `lifelog://applied-science/scientific-reflection-contract` | full reflection protocol | required for reflection |
| `lifelog://applied-science/methodology/{methodology_id}` | one full selected methodology | only 31 explicit identifiers are allowlisted |

The methodology resource is a URI template, not a filesystem reader. An unknown identifier, including a traversal-like value, is rejected. Valid identifiers are the filenames without `.md` listed in [methodology_index.md](methodology_index.md), for example `decision_journal`, `habit_theory` and `n_of_1`.

### Tool-only client access

Some MCP hosts expose only tools to the model. The server therefore also publishes four read-only tools, registered from `app/tools/mcp_catalog.py`:

| Tool | Input | Result | Safety boundary |
|---|---|---|---|
| `lifelog_list_resources` | none | static resource metadata and URI templates | reads the FastMCP resource registry only |
| `lifelog_read_resource` | exact `uri` | URI, MIME type, UTF-8 content and byte count | static URI or the existing 31-item methodology allowlist only; no file paths |
| `lifelog_list_prompts` | none | prompt names, descriptions and declared arguments | reads the FastMCP prompt registry only |
| `lifelog_get_prompt` | `name`, optional string `arguments` map | MCP-compatible `description` and `messages` | prompt name must be registered; prompt is rendered by FastMCP, not copied |

Both direct MCP operations and these tools use the same FastMCP registrations. Resource responses have a 128 KiB limit and prompt responses a 64 KiB limit; the server rejects an oversized response rather than silently truncating it. The catalog tools do not accept user identifiers, do not open a database session, and cannot read arbitrary paths.

## 4. Scientific Reflection Prompt

The MCP prompt is named `scientific_reflection`. It is an instruction artifact, not an analytical tool and not an automatic trigger. A client explicitly renders it before a substantial analysis.

The prompt instructs ChatGPT to:

1. Bound the user's task and select the consent level.
2. Read the contract, standards and methodology index.
3. Retrieve full text only for selected methodology documents.
4. Retrieve minimal relevant data through existing owned-data tools.
5. Separate facts, repetition, hypotheses, alternatives and recommendations.
6. State conflicts, missing dates, incomplete data, level-C limits and lack of causality.
7. Produce a proportionate response using the contract's response format.

It prohibits diagnosis, hidden-motive claims, persistent consent assumptions, automatic profiling, cross-user retrieval and mass scanning.

## 5. Existing data tools used by reflection

No new data-access tool was added. ChatGPT selects from the following only when relevant:

| Need | Existing MCP tool | Boundaries |
|---|---|---|
| known memory | `get_memory` | returns only the requesting user's record; content limit 8,000 chars |
| focused lexical retrieval | `search_memories` | request-user FTS; optional type/date filters; 1–50 results |
| defined historical period | `memory_timeline` | at least one event-time boundary; excludes undated records |
| semantic matching | `semantic_search_memories` | request-user cosine search; use only when semantic matching is needed |
| financial record relevant to a decision | `query_finance` | request-user structured finance query with filters |

`get_memory`, searches, timeline and finance queries resolve the authenticated request user through the existing dependency layer. The new static resources never query PostgreSQL and cannot receive a user identifier, so they cannot bypass or weaken these ownership checks.

## 6. Operational workflow

1. Render `scientific_reflection` for a request that needs structured reflection.
2. Classify the task as a concrete event, repeated pattern, decision, habit, interaction, wellbeing question or personal hypothesis.
3. Confirm scope when the request is extended, or obtain explicit in-conversation confirmation for a sensitive Level 3 analysis.
4. Read index, standards and contract; select the smallest adequate method set and read their full documents.
5. Use existing tools for the minimum relevant records. Do not infer an absent event from an absent record.
6. Apply the contract: count observations, preserve dates/unknowns, inspect counterexamples and list alternative explanations.
7. Give a bounded conclusion and a voluntary, reversible next step with an evaluation criterion where useful.
8. Treat later reported results as new observations, not proof of a general causal mechanism.

## 7. Consent and sensitive information

The prompt implements the three consent levels from the contract in the current conversation only:

- **Level 1:** a concrete question or event; use only necessary facts.
- **Level 2:** several events or a time period; confirm topic and time range when not explicit.
- **Level 3:** sensitive relationships, family, enduring behavioural themes or personal distress; explicitly confirm desired depth, boundaries and relevant context before retrieval.

No consent is stored in LifeLog. A previous reflection does not authorize a new extended or sensitive search. Sensitive data are minimized; third-party information is treated as the user's account, not evidence of another person's motive or condition. Acute safety risks take priority over scientific reflection.

## 8. Limits and scientific safeguards

The [scientific standards](scientific_standards.md) and [contract](scientific_reflection_contract.md) are the source of truth. Evidence levels A/B/C qualify a methodology's research base, not the truth of a result for one person. The prompt must identify insufficient data, conflicting records, missing dates, alternative causes and conflict between methodologies instead of producing a forced conclusion.

The implementation has no mechanism to verify a user's conversational consent beyond the current client context. It deliberately does not save interpretations, consent, a psychological profile, or an analysis outcome. A durable consent UX would require an independently approved design.

## 9. Example scenarios

### A. One memory

For “help me understand memory 42”, use `get_memory(42)`, read a narrowly relevant method such as Cognitive Model, and distinguish the recorded event from interpretation. Do not scan related history unless the user expands the request.

### B. Repeated behaviour in a period

For “is this pattern recurring in March?”, confirm the time range if needed, use a focused `search_memories` and/or bounded `memory_timeline`, report the number of records and counterexamples, then use Habit Theory or Self-Regulation. A pattern is not a cause.

### C. Decision review

For “was my decision sound?”, retrieve only records available at the decision time, use Decision Journal or Decision Theory, identify alternatives and distinguish decision quality from outcome luck.

### D. Insufficient data

If records do not contain the required context, say so directly, do not invent details, and offer a focused clarification or a safe future observation.

### E. Sensitive relationship analysis

For a request to deeply analyse a relationship, first obtain Level 3 confirmation. Use only the agreed context and never diagnose or infer hidden motives of the other person.

### F. Method conflict

If, for example, an attribution explanation and a situational/social explanation both fit, describe the conflict, their limits and what observation could distinguish them. Do not select one for rhetorical certainty.

## 10. Verification scenarios

| Scenario | Verification | Result |
|---|---|---|
| A–F prompt behaviour | prompt text requires bounded retrieval, alternatives, insufficient-data disclosure and Level 3 confirmation | covered by `tests/test_applied_science_integration.py` |
| G. User-data isolation | new resources have no DB/user input; existing tool isolation remains enforced by request-user checks | static resource path allowlist tested; existing ownership tests retained |
| H. Library access | static resource list and methodology URI template expose index, standards, contract and selected full document | covered by `tests/test_applied_science_integration.py` |
| I. Tool-only library access | catalog tools list and render registered resources/prompts, including all 31 methodology URIs | covered by `tests/test_mcp_catalog_tools.py` |

These are integration-contract tests, not tests of an autonomous model's reasoning. The server intentionally delegates the final scientific judgement to ChatGPT under the prompt and contract.

## 11. Updating the library

1. Edit a methodology or standards Markdown file under `docs/applied_science/`.
2. Keep the 12-section methodology structure, evidence labels and internal links valid.
3. If adding or removing a methodology, update `methodology_index.md` and the explicit allowlist in `app/resources/applied_science.py` together.
4. Run the Applied Science integration test and the library link/structure checks.
5. Review the prompt only when contract requirements change; do not make it less strict than the contract.

## 12. Stage 4 candidates

Stage 4 can evaluate the contract on volunteered real-life tasks, the calibration of explanations, usefulness of recommendations and gaps in library coverage. It must not be treated as authorization for persistent profiling, broad retrospective scanning or durable consent storage.
