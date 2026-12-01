"""Registration and safety checks for the Applied Science MCP integration."""

import asyncio
import unittest

import pytest

import app.main  # noqa: F401 - registers production MCP resources and prompts
from app.core.mcp import mcp
from app.resources.applied_science import (
    _METHODOLOGY_PATHS,
    methodology_document,
    methodology_index,
    scientific_reflection_contract,
    scientific_standards,
)


@pytest.fixture(autouse=True)
def reset_isolated_database():
    """Static resource/prompt checks do not need the shared SQLite fixture."""
    yield


class AppliedScienceIntegrationTestCase(unittest.TestCase):
    """Verify static resources and the contract-oriented prompt without user data."""

    def test_library_resources_expose_required_documents(self) -> None:
        resources = asyncio.run(mcp.list_resources())
        resource_uris = {str(resource.uri) for resource in resources}

        self.assertTrue(
            {
                "lifelog://applied-science/readme",
                "lifelog://applied-science/methodology-index",
                "lifelog://applied-science/scientific-standards",
                "lifelog://applied-science/scientific-reflection-contract",
            }.issubset(resource_uris)
        )

    def test_all_31_methodologies_are_allowlisted_and_readable(self) -> None:
        self.assertEqual(len(_METHODOLOGY_PATHS), 31)
        for methodology_id in _METHODOLOGY_PATHS:
            self.assertTrue(methodology_document(methodology_id).startswith("# "))
        self.assertIn("# Decision Journal", methodology_document("decision_journal"))
        self.assertIn("# Habit Theory", methodology_document("habit_theory"))
        self.assertIn("Fogg Behavior Model", methodology_index())
        self.assertIn("Внутренняя классификация доказательности", scientific_standards())
        self.assertIn("Протокол Scientific Reflection", scientific_reflection_contract())

        templates = asyncio.run(mcp.list_resource_templates())
        template_uris = {str(template.uriTemplate) for template in templates}
        self.assertIn(
            "lifelog://applied-science/methodology/{methodology_id}", template_uris
        )

    def test_methodology_resource_rejects_arbitrary_paths(self) -> None:
        with self.assertRaises(ValueError):
            methodology_document("../../app/core/mcp")

    def test_scientific_reflection_prompt_is_registered_and_safe(self) -> None:
        prompt = asyncio.run(mcp.get_prompt("scientific_reflection"))
        self.assertEqual(len(prompt.messages), 1)
        content = prompt.messages[0].content
        text = getattr(content, "text", None)
        self.assertIsInstance(text, str)
        self.assertIn("Scientific Reflection Contract", text)
        self.assertIn("lifelog://applied-science/methodology-index", text)
        self.assertIn("get_memory", text)
        self.assertIn("search_memories", text)
        self.assertIn("query_finance", text)
        self.assertIn("do not mass-scan a history", text.lower())
        self.assertIn("Never diagnose", text)
        self.assertIn("data conflict", text)
        self.assertIn("explicit confirmation", text)
        self.assertIn("time range", text)
        self.assertIn("insufficient", text)
