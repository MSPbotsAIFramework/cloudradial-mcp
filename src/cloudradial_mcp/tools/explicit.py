"""Tools shipped switched off: hidden and refused unless the caller asks for them by header.

Shared by every vendor server (T-725); keep the copies identical. A gated tool carries
`_meta.requiresExplicitGrant: true`. Requests without HEADER neither list nor run it, so agents that
use this server directly keep exactly the tools they had. The MSPbots Context Engine sends HEADER to
list them and offers one only where an administrator has granted it by name.

HEADER is not a credential: the vendor credentials of the request still decide what can be done.

Limits:
- Install on the server that answers requests: tools of a server mounted into another are not gated by the inner one.
- In-process `mcp.list_tools()` / `mcp.call_tool()` skip the gate; nothing that answers a request may use them.
- A hand-written tool that is gated must also leave the lists the server gives in its own text, such as navigation.
- The handlers belong to the low-level `mcp` server, so keep it locked and rerun test_explicit.py on upgrade.
"""
from mcp import types
from mcp.server.lowlevel.server import request_ctx

HEADER = "x-mspbots-explicit-tools"
MARK = "requiresExplicitGrant"


def opened(_name: str | None = None) -> bool:
    """Whether the MCP request being handled asked for gated tools."""
    try:
        request = request_ctx.get().request
    except LookupError:
        return False
    headers = getattr(request, "headers", None)
    return headers is not None and headers.get(HEADER) == "1"


def install(mcp, names) -> None:
    """Gate the named tools of a FastMCP server (mcp 1.x or standalone fastmcp 2.x). May be called again."""
    server = mcp._mcp_server
    gated = getattr(server, "_explicit_tools", None)
    if gated is not None:
        gated.update(names)
        return
    gated = server._explicit_tools = set(names)
    list_tools = server.request_handlers[types.ListToolsRequest]
    call_tool = server.request_handlers[types.CallToolRequest]

    async def listed(request):
        result = await list_tools(request)
        tools = []
        for tool in result.root.tools:
            if tool.name in gated:
                if not opened():
                    continue
                tool = tool.model_copy(update={"meta": {**(tool.meta or {}), MARK: True}})
            tools.append(tool)
        return types.ServerResult(result.root.model_copy(update={"tools": tools}))

    async def called(request):
        if request.params.name in gated and not opened():
            text = types.TextContent(type="text", text=f"Unknown tool: {request.params.name}")
            return types.ServerResult(types.CallToolResult(content=[text], isError=True))
        return await call_tool(request)

    server.request_handlers[types.ListToolsRequest] = listed
    server.request_handlers[types.CallToolRequest] = called
