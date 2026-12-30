"""Exercise taxi categories through the registered FastMCP tools."""

import asyncio
from decimal import Decimal
from uuid import uuid4

import pytest

from app.core.mcp import mcp
from app.tools import finance, query_finance  # noqa: F401 - register tools


CATEGORIES = ("taxi_income", "taxi_commission", "taxi_tax", "taxi_fuel")


def test_taxi_categories_in_mcp_schemas():
    tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}
    for name in ("create_finance_event", "update_finance_item", "query_finance"):
        tool = tools[name]
        assert set(CATEGORIES) <= set(tool.inputSchema["$defs"]["FinanceCategory"]["enum"])
        assert all(category in tool.description for category in CATEGORIES)
    output = tools["query_finance"].outputSchema
    assert set(CATEGORIES) <= set(output["$defs"]["FinanceCategory"]["enum"])


def call(name, **arguments):
    return asyncio.run(mcp.call_tool(name, arguments))[1]


@pytest.mark.parametrize("category", CATEGORIES)
def test_taxi_operations(category):
    operation = "income" if category == "taxi_income" else "expense"
    place = f"taxi-{uuid4()}"
    filters = dict(operation_type=operation, category=category, place=place)
    for label, amount in [(category, "100.25"), ("other", "30.50")]:
        item = dict(name="Taxi shift", category=label, quantity=1, unit="pcs", total_price=amount)
        event = dict(operation_type=operation, place=place, items=[item], total_amount=amount)
        created = call("create_finance_event", event=event)
        assert created["status"] == "created"

    result = call("query_finance", mode="transactions", product_name="SHIFT", **filters)
    assert [row["category"] for row in result["transactions"]] == [category]
    assert call("query_finance", **filters)["total"] == "100.25"
    other = call("query_finance", mode="transactions", category="other",
                 operation_type=operation, place=place)["transactions"][0]
    updated = call("update_finance_item", event_id=created["id"], item_id=other["item_id"],
                   changes={"category": category})
    assert updated["status"] == "updated"
    summary = call("query_finance", mode="summary", **filters)
    assert summary["total"] == "130.75"
    group, = summary["items"]
    assert group["category"] == category
    assert group["transaction_count"] == 2
    assert group["amount"] == "130.75"


def test_empty_taxi_summary():
    summary = call("query_finance", mode="summary", category="taxi_tax", place=str(uuid4()))
    assert Decimal(summary["total"]) == 0
    assert summary["statistics"]["transaction_count"] == 0
    assert summary["items"] == []
