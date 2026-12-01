"""Expose the versioned Applied Science Markdown library as safe MCP resources."""

from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from app.core.mcp import mcp


_REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
_LIBRARY_ROOT = _REPOSITORY_ROOT / "docs" / "applied_science"
_RESOURCE_BASE_URI = "lifelog://applied-science"


_METHODOLOGY_PATHS: Mapping[str, Path] = MappingProxyType(
    {
        "fogg_behavior_model": _LIBRARY_ROOT / "behavioral_science/fogg_behavior_model.md",
        "habit_theory": _LIBRARY_ROOT / "behavioral_science/habit_theory.md",
        "implementation_intentions": _LIBRARY_ROOT
        / "behavioral_science/implementation_intentions.md",
        "woop": _LIBRARY_ROOT / "behavioral_science/woop.md",
        "self_regulation": _LIBRARY_ROOT / "behavioral_science/self_regulation.md",
        "cognitive_model": _LIBRARY_ROOT / "cognitive_science/cognitive_model.md",
        "cognitive_biases": _LIBRARY_ROOT / "cognitive_science/cognitive_biases.md",
        "prospect_theory": _LIBRARY_ROOT / "cognitive_science/prospect_theory.md",
        "temporal_discounting": _LIBRARY_ROOT / "cognitive_science/temporal_discounting.md",
        "attribution_theory": _LIBRARY_ROOT / "cognitive_science/attribution_theory.md",
        "decision_journal": _LIBRARY_ROOT / "decision_science/decision_journal.md",
        "premortem": _LIBRARY_ROOT / "decision_science/premortem.md",
        "recognition_primed_decision": _LIBRARY_ROOT
        / "decision_science/recognition_primed_decision.md",
        "decision_theory": _LIBRARY_ROOT / "decision_science/decision_theory.md",
        "game_theory": _LIBRARY_ROOT / "decision_science/game_theory.md",
        "attachment_theory": _LIBRARY_ROOT / "social_science/attachment_theory.md",
        "social_exchange_theory": _LIBRARY_ROOT
        / "social_science/social_exchange_theory.md",
        "stress_and_coping": _LIBRARY_ROOT / "social_science/stress_and_coping.md",
        "social_psychology": _LIBRARY_ROOT / "social_science/social_psychology.md",
        "field_theory": _LIBRARY_ROOT / "social_science/field_theory.md",
        "self_determination_theory": _LIBRARY_ROOT
        / "motivation_and_wellbeing/self_determination_theory.md",
        "perma": _LIBRARY_ROOT / "motivation_and_wellbeing/perma.md",
        "act_values": _LIBRARY_ROOT / "motivation_and_wellbeing/act_values.md",
        "subjective_wellbeing": _LIBRARY_ROOT
        / "motivation_and_wellbeing/subjective_wellbeing.md",
        "deliberate_practice": _LIBRARY_ROOT / "learning_science/deliberate_practice.md",
        "learning_and_memory": _LIBRARY_ROOT / "learning_science/learning_and_memory.md",
        "feedback_loops": _LIBRARY_ROOT / "learning_science/feedback_loops.md",
        "n_of_1": _LIBRARY_ROOT / "experimental_methods/n_of_1.md",
        "single_case_design": _LIBRARY_ROOT
        / "experimental_methods/single_case_design.md",
        "hypothesis_testing": _LIBRARY_ROOT
        / "experimental_methods/hypothesis_testing.md",
        "behavioral_experiments": _LIBRARY_ROOT
        / "experimental_methods/behavioral_experiments.md",
    }
)


def _read_library_file(path: Path) -> str:
    """Read an explicitly allowlisted documentation file as UTF-8 text."""
    return path.read_text(encoding="utf-8")


@mcp.resource(
    f"{_RESOURCE_BASE_URI}/readme",
    name="applied-science-readme",
    description="Overview, status, and safe use of the LifeLog Applied Science library.",
    mime_type="text/markdown",
)
def applied_science_readme() -> str:
    """Return the Applied Science library overview."""
    return _read_library_file(_LIBRARY_ROOT / "README.md")


@mcp.resource(
    f"{_RESOURCE_BASE_URI}/methodology-index",
    name="applied-science-methodology-index",
    description="Index of all Applied Science methodologies, use cases, and evidence levels.",
    mime_type="text/markdown",
)
def methodology_index() -> str:
    """Return the methodology index used to select a relevant approach."""
    return _read_library_file(_LIBRARY_ROOT / "methodology_index.md")


@mcp.resource(
    f"{_RESOURCE_BASE_URI}/scientific-standards",
    name="applied-science-scientific-standards",
    description="Evidence, uncertainty, privacy, and non-diagnostic rules for Applied Science.",
    mime_type="text/markdown",
)
def scientific_standards() -> str:
    """Return the library-wide scientific standards."""
    return _read_library_file(_LIBRARY_ROOT / "scientific_standards.md")


@mcp.resource(
    f"{_RESOURCE_BASE_URI}/scientific-reflection-contract",
    name="scientific-reflection-contract",
    description="Required protocol for scientific reflection over personal LifeLog data.",
    mime_type="text/markdown",
)
def scientific_reflection_contract() -> str:
    """Return the Scientific Reflection Contract."""
    return _read_library_file(_LIBRARY_ROOT / "scientific_reflection_contract.md")


@mcp.resource(
    f"{_RESOURCE_BASE_URI}/methodology/{{methodology_id}}",
    name="applied-science-methodology",
    description=(
        "Full Markdown for one allowlisted methodology. Use an identifier from "
        "the methodology index, for example `decision_journal` or `habit_theory`."
    ),
    mime_type="text/markdown",
)
def methodology_document(methodology_id: str) -> str:
    """Return one methodology by its documented identifier without arbitrary file access."""
    path = _METHODOLOGY_PATHS.get(methodology_id)
    if path is None:
        supported = ", ".join(sorted(_METHODOLOGY_PATHS))
        raise ValueError(
            f"Unknown Applied Science methodology_id {methodology_id!r}. "
            f"Supported identifiers: {supported}"
        )
    return _read_library_file(path)
