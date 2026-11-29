"""Local subprocess fixture for the real MCP SDK integration test."""
from mcp.server.fastmcp import FastMCP

server = FastMCP('Nova test fixture')


@server.tool()
def echo(text: str) -> str:
    """Echo fixture text without accessing any external service."""
    return 'Echo: ' + text


if __name__ == '__main__':
    server.run(transport='stdio')
