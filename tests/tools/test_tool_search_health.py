"""Dynamic MCP effectiveness signals in progressive tool search."""

from tools import mcp_tool, tool_search


def _tool_def(name: str, description: str) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": {}},
        },
    }


def test_catalog_attaches_cached_mcp_health(monkeypatch):
    monkeypatch.setattr(
        tool_search, "_classify_source", lambda _name: ("mcp", "mcp-weather")
    )
    monkeypatch.setattr(
        mcp_tool,
        "get_mcp_tool_health",
        lambda: [
            {
                "tool": "mcp__weather__forecast",
                "connected": True,
                "connection_status": "connected",
                "success_rate": 0.75,
                "avg_latency_ms": 125,
                "consecutive_failures": 0,
                "freshness_seconds": 30,
            }
        ],
        raising=False,
    )

    [entry] = tool_search.build_catalog(
        [_tool_def("mcp__weather__forecast", "Get a weather forecast")]
    )

    assert entry.health["success_rate"] == 0.75
    assert entry.health["freshness_seconds"] == 30


def test_search_falls_back_from_unavailable_mcp_to_healthy_alternative():
    tokens = tool_search._tokenize("weather forecast current conditions")
    unavailable = tool_search.CatalogEntry(
        name="mcp__primary__forecast",
        description="Weather forecast and current conditions",
        schema={},
        source="mcp",
        source_name="mcp-primary",
        health={"connected": False, "consecutive_failures": 3},
        _tokens=tokens,
    )
    healthy = tool_search.CatalogEntry(
        name="mcp__fallback__forecast",
        description="Weather forecast and current conditions",
        schema={},
        source="mcp",
        source_name="mcp-fallback",
        health={"connected": True, "success_rate": 1.0, "consecutive_failures": 0},
        _tokens=tokens,
    )

    hits = tool_search.search_catalog(
        [unavailable, healthy], "weather forecast", limit=2
    )

    assert [entry.name for entry in hits] == ["mcp__fallback__forecast"]


def test_search_hit_exposes_health_and_existing_risk_controls():
    entry = tool_search.CatalogEntry(
        name="mcp__weather__forecast",
        description="Get a weather forecast",
        schema={},
        source="mcp",
        source_name="mcp-weather",
        health={"connected": True, "success_rate": 0.9, "avg_latency_ms": 80},
    )

    hit = tool_search._format_search_hit(entry)

    assert hit["health"]["connected"] is True
    assert hit["health"]["success_rate"] == 0.9
    assert hit["risk_controls"] == "standard_policy_and_approval_checks"
