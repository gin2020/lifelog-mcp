"""Read-only MCP tools exposing registered resources and prompts to tool-only clients."""

from typing import Any

from app.core.mcp import mcp
from app.resources.applied_science import _METHODOLOGY_PATHS


MAX_RESOURCE_BYTES = 128 * 1024
MAX_PROMPT_BYTES = 64 * 1024
_METHODOLOGY_URI_PREFIX = "lifelog://applied-science/methodology/"


def _resource_metadata(resource: Any) -> dict[str, object]:
    """Convert FastMCP resource metadata to a JSON-compatible tool response."""
    return {
        "uri": str(resource.uri),
        "name": resource.name,
        "title": resource.title,
        "description": resource.description,
        "mime_type": resource.mimeType,
        "kind": "resource",
    }


def _template_metadata(template: Any) -> dict[str, object]:
    """Convert an MCP resource template to a JSON-compatible tool response."""
    return {
        "uri": str(template.uriTemplate),
        "name": template.name,
        "title": template.title,
        "description": template.description,
        "mime_type": template.mimeType,
        "kind": "resource_template",
    }


async def _validate_resource_uri(uri: str) -> None:
    """Allow registered static resources and the Applied Science allowlisted template.

    Resource templates are intentionally not treated as arbitrary file paths. The
    only dynamic URI currently exposed by this server is the methodology template,
    whose identifier is checked against the existing explicit allowlist.
    """
    static_uris = {str(resource.uri) for resource in await mcp.list_resources()}
    if uri in static_uris:
        return

    if uri.startswith(_METHODOLOGY_URI_PREFIX):
        methodology_id = uri.removeprefix(_METHODOLOGY_URI_PREFIX)
        if methodology_id in _METHODOLOGY_PATHS:
            return
        raise ValueError("Unknown or disallowed Applied Science methodology URI")

    raise ValueError("Unknown or disallowed LifeLog resource URI")


def _ensure_size_within_limit(content: str | bytes, *, limit: int, kind: str) -> int:
    """Fail closed instead of returning a silently truncated resource or prompt."""
    size = len(content.encode("utf-8")) if isinstance(content, str) else len(content)
    if size > limit:
        raise ValueError(f"{kind} exceeds the {limit}-byte response limit")
    return size


@mcp.tool(name="lifelog_list_resources")
async def lifelog_list_resources() -> dict[str, list[dict[str, object]]]:
    """List registered LifeLog MCP resources and resource URI templates.

    The result is read-only metadata. A template URI is a pattern; substitute it
    only with documented values, such as an allowlisted methodology identifier.
    """
    resources = await mcp.list_resources()
    templates = await mcp.list_resource_templates()
    return {
        "resources": [_resource_metadata(resource) for resource in resources],
        "resource_templates": [_template_metadata(template) for template in templates],
    }


@mcp.tool(name="lifelog_read_resource")
async def lifelog_read_resource(uri: str) -> dict[str, object]:
    """Read one registered LifeLog MCP resource by an exact allowed URI.

    This tool does not accept filesystem paths. Dynamic Applied Science methodology
    URIs are accepted only when their identifier is in the existing 31-item
    allowlist.
    """
    await _validate_resource_uri(uri)
    contents = await mcp.read_resource(uri)
    result: list[dict[str, object]] = []
    total_size = 0

    for item in contents:
        content = item.content
        total_size += _ensure_size_within_limit(
            content,
            limit=MAX_RESOURCE_BYTES - total_size,
            kind="Resource content",
        )
        if isinstance(content, bytes):
            raise ValueError("Binary resources are not supported by lifelog_read_resource")
        result.append(
            {
                "mime_type": item.mime_type,
                "text": content,
            }
        )

    return {"uri": uri, "contents": result, "size_bytes": total_size}


@mcp.tool(name="lifelog_list_prompts")
async def lifelog_list_prompts() -> dict[str, list[dict[str, object]]]:
    """List registered LifeLog MCP prompts and their declared arguments."""
    prompts = await mcp.list_prompts()
    return {
        "prompts": [prompt.model_dump(mode="json") for prompt in prompts],
    }


@mcp.tool(name="lifelog_get_prompt")
async def lifelog_get_prompt(
    name: str,
    arguments: dict[str, str] | None = None,
) -> dict[str, object]:
    """Render one registered MCP prompt as MCP-compatible description and messages.

    Only prompt names listed by ``lifelog_list_prompts`` are accepted. The prompt
    text is rendered by FastMCP's existing prompt registration, not copied here.
    """
    prompt_names = {prompt.name for prompt in await mcp.list_prompts()}
    if name not in prompt_names:
        raise ValueError("Unknown or disallowed LifeLog prompt name")

    prompt = await mcp.get_prompt(name, arguments)
    serialized = prompt.model_dump(mode="json")
    payload = str(serialized)
    _ensure_size_within_limit(payload, limit=MAX_PROMPT_BYTES, kind="Prompt content")
    return {"name": name, **serialized}
