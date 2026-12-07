"""What her two small MCP servers (mcp_lookups.py, mcp_tasks.py) share: the
bearer token kept in a key file, and the JSON-RPC envelope."""
import hmac
import secrets


def read_token(key_file, create=False) -> str:
    """The bearer token in key_file, made once when create is set. '' when
    there is none."""
    try:
        value = key_file.read_text(encoding="utf-8-sig").strip()
    except OSError:
        value = ""
    if not value and create:
        key_file.parent.mkdir(parents=True, exist_ok=True)
        value = secrets.token_urlsafe(32)
        key_file.write_text(value + "\n", encoding="utf-8")
    return value


def bearer_matches(header, expected) -> bool:
    """True when an Authorization header carries exactly the expected token."""
    if not expected or not header or not header.lower().startswith("bearer "):
        return False
    return hmac.compare_digest(header[7:].strip().encode(), expected.encode())


def rpc(request_id, result=None, error=None):
    body = {"jsonrpc": "2.0", "id": request_id}
    body.update({"error": error} if error else {"result": result})
    return body
