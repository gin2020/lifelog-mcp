"""Tests for read-only tool access to registered MCP resources and prompts."""

import asyncio
import json

import pytest

import app.main  # noqa: F401 - registers the production MCP server components
from app.core.mcp import mcp
from app.resources.applied_science import _METHODOLOGY_PATHS
from app.tools.mcp_catalog import (
    lifelog_get_prompt,
    lifelog_list_prompts,
    lifelog_list_resources,
    lifelog_read_resource,
)


@pytest.fixture(autouse=True)
def reset_isolated_database():
    """Catalog tools are static and must not create or use a test database."""
    yield


def test_catalog_tools_are_registered_with_client_visible_schemas() -> None:
    tools = asyncio.run(mcp.list_tools())
    schemas = {tool.name: tool.inputSchema for tool in tools}

    assert set(schemas) >= {
        "lifelog_list_resources",
        "lifelog_read_resource",
        "lifelog_list_prompts",
        "lifelog_get_prompt",
    }
    assert schemas["lifelog_read_resource"]["required"] == ["uri"]
    assert schemas["lifelog_get_prompt"]["required"] == ["name"]


def test_list_and_read_all_applied_science_resources() -> None:
    catalog = asyncio.run(lifelog_list_resources())
    static_resources = {
        item["uri"]: item
        for item in catalog["resources"]
        if item["uri"].startswith("lifelog://applied-science/")
    }
    required_uris = {
        "lifelog://applied-science/readme",
        "lifelog://applied-science/methodology-index",
        "lifelog://applied-science/scientific-standards",
        "lifelog://applied-science/scientific-reflection-contract",
    }

    assert required_uris <= set(static_resources)
    assert all(item["mime_type"] == "text/markdown" for item in static_resources.values())
    assert {
        item["uri"] for item in catalog["resource_templates"]
    } >= {"lifelog://applied-science/methodology/{methodology_id}"}

    for uri in {item["uri"] for item in catalog["resources"]}:
        response = asyncio.run(lifelog_read_resource(uri))
        assert response["uri"] == uri
        assert response["size_bytes"] > 0
        assert response["contents"][0]["text"]

    for uri in required_uris:
        response = asyncio.run(lifelog_read_resource(uri))
        assert response["contents"][0]["mime_type"] == "text/markdown"
        assert response["contents"][0]["text"].startswith("# ")


def test_all_31_methodologies_are_available_only_by_allowlisted_uri() -> None:
    assert len(_METHODOLOGY_PATHS) == 31
    for methodology_id in _METHODOLOGY_PATHS:
        response = asyncio.run(
            lifelog_read_resource(
                f"lifelog://applied-science/methodology/{methodology_id}"
            )
        )
        assert response["contents"][0]["text"].startswith("# ")

    for uri in (
        "lifelog://applied-science/methodology/unknown",
        "lifelog://applied-science/methodology/../../app/core/mcp",
        "lifelog://applied-science/methodology/%2E%2E%2Fapp",
        "file:///root/lifelog-mcp/docs/applied_science/README.md",
    ):
        with pytest.raises(ValueError):
            asyncio.run(lifelog_read_resource(uri))


def test_list_and_render_scientific_reflection_prompt_in_mcp_format() -> None:
    catalog = asyncio.run(lifelog_list_prompts())
    prompt_metadata = next(
        prompt for prompt in catalog["prompts"] if prompt["name"] == "scientific_reflection"
    )
    assert prompt_metadata["title"] == "Scientific Reflection"
    assert prompt_metadata["description"] == (
        "Apply the LifeLog Applied Science library and Scientific Reflection "
        "Contract to a bounded user question without automated profiling."
    )
    assert prompt_metadata["arguments"] == []

    prompt = asyncio.run(lifelog_get_prompt("scientific_reflection"))
    assert prompt["name"] == "scientific_reflection"
    assert prompt["description"] == prompt_metadata["description"]
    assert prompt["messages"][0]["role"] == "user"
    assert prompt["messages"][0]["content"]["type"] == "text"
    assert "Scientific Reflection Contract" in prompt["messages"][0]["content"]["text"]
    json.dumps(prompt)

    with pytest.raises(ValueError):
        asyncio.run(lifelog_get_prompt("unknown_prompt"))


def test_registered_tools_can_be_called_without_user_data_access() -> None:
    """The catalog calls the MCP registry only; they have no DB/user arguments."""
    _, structured = asyncio.run(mcp.call_tool("lifelog_list_prompts", {}))
    assert structured == asyncio.run(lifelog_list_prompts())
    _, structured = asyncio.run(mcp.call_tool("lifelog_list_resources", {}))
    assert structured == asyncio.run(lifelog_list_resources())
