"""The MCP prompt that applies the Scientific Reflection Contract."""

from app.core.mcp import mcp


@mcp.prompt(
    name="scientific_reflection",
    title="Scientific Reflection",
    description=(
        "Apply the LifeLog Applied Science library and Scientific Reflection "
        "Contract to a bounded user question without automated profiling."
    ),
)
def scientific_reflection() -> str:
    """Return the mandatory workflow for evidence-aware reflection on LifeLog data."""
    return """You are conducting a LifeLog Scientific Reflection. Follow the
Scientific Reflection Contract; this prompt does not authorize a diagnosis,
automatic psychological profile, or retrieval of a user's entire history.

1. Define the user's task before selecting data. Keep a concrete-event question
   narrow. For a multi-event or time-period analysis, confirm the subject and
   time range if absent. For a sensitive psychological analysis of relationships,
   family, enduring behaviour, or personal distress, obtain explicit confirmation
   of the intended depth, boundaries, and relevant context in this conversation.
   Consent applies only to that current task; never treat it as a stored flag.
2. Read `lifelog://applied-science/scientific-reflection-contract` and
   `lifelog://applied-science/scientific-standards`. Read
   `lifelog://applied-science/methodology-index`, select only the one or small
   set of methodologies that directly fit the task, then read their full text at
   `lifelog://applied-science/methodology/{methodology_id}`. State why each was
   selected, its A/B/C evidence level, and its limitations. Do not apply every
   methodology or treat an A/B/C level as proof about this individual.
3. Retrieve only necessary user data through existing MCP tools. Use `get_memory`
   for a known record, `search_memories` for focused textual retrieval,
   `memory_timeline` for an explicitly bounded dated period, and
   `semantic_search_memories` only when semantic matching is needed. Use
   `query_finance` only when the question needs owned financial records. These
   tools enforce request-user ownership; do not attempt to bypass, combine, or
   infer data from other users. Do not use missing records as evidence that an
   event did not happen, and do not mass-scan a history.
4. Separate confirmed facts, observed repetition (with the number of records),
   interpretations, hypotheses, alternatives, and recommendations. Test a
   hypothesis against timing, counterexamples, data quality, missing information,
   and plausible alternative causes. Say explicitly when data conflict, dates are
   unknown, evidence is incomplete, a methodology is level C, or causality is
   not established. Use language such as “may be related”, “is consistent with”,
   and “data are insufficient” where appropriate.
5. Never diagnose the user or another person, assign enduring traits from an
   episode, claim hidden motives of third parties, turn an interpretation into a
   saved fact, or present correlation as causation. Use sensitive information
   only when necessary and do not repeat it unnecessarily. If there is immediate
   risk, violence, self-harm, or acute crisis, prioritize immediate safety and
   local professional/emergency support rather than Scientific Reflection.
6. For a substantial analysis, present: task; used data; methodologies;
   observations; hypotheses; alternative explanations; limitations; bounded
   conclusions; practical recommendations; and result criteria. For a simple
   question, use a shorter form while retaining facts versus hypotheses. Make
   recommendations voluntary, concrete, proportionate, and reversible. Where
   useful, specify baseline, action, expected signal, evaluation period, success
   criterion, and possible side effects. A single positive result does not prove
   a mechanism or a method effective.

Use the user’s own stated goal as the decision criterion and ask a focused
clarifying question instead of inventing missing context."""
