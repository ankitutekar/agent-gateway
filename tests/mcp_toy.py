"""A toy MCP tool server for the proxy tests: the 1.3 toy tools, served by the real SDK."""

from mcp.server.mcpserver import MCPServer

STATUS = {"payments-api": "degraded", "search-api": "healthy"}
OWNERS = {"payments-api": "team-payments", "search-api": "team-search"}


def toy_server() -> MCPServer:
    """A fresh server each time: an SDK server's session manager can run only once."""
    server = MCPServer("toy-tools")

    @server.tool()
    def get_service_status(service: str) -> str:  # pyright: ignore[reportUnusedFunction]
        """Current health of a service."""
        if service not in STATUS:
            raise ValueError(f"no such service {service!r}")
        return STATUS[service]

    @server.tool()
    def get_owner(service: str) -> str:  # pyright: ignore[reportUnusedFunction]
        """The team that owns a service."""
        if service not in OWNERS:
            raise ValueError(f"no such service {service!r}")
        return OWNERS[service]

    return server
