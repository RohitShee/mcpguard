"""Lazy JSON-RPC decoding.

Guard only needs a few fields of each message (id, method, and later the tool name).
`msgspec.Raw` keeps `params` / `result` / `error` as untouched bytes, so the big parts of
a message (file contents, search results) are never parsed. This is the main speed trick.
"""

from __future__ import annotations

import msgspec

# Standard JSON-RPC code
PARSE_ERROR = -32700

# Guard's own codes, in the range JSON-RPC reserves for applications (-32000..-32099)
POLICY_DENIED = -32001
RATE_LIMITED = -32002
UPSTREAM_UNAVAILABLE = -32003
UPSTREAM_TIMEOUT = -32004


class Envelope(msgspec.Struct):
    jsonrpc: str = "2.0"
    id: int | str | None = None
    method: str | None = None
    # msgspec.Raw can't sit in a union (`Raw | None` rejects objects), so "absent" is an
    # empty Raw instead: `if env.params:` is False when the field was missing.
    params: msgspec.Raw = msgspec.Raw()
    result: msgspec.Raw = msgspec.Raw()
    error: msgspec.Raw = msgspec.Raw()

    @property
    def kind(self) -> str:
        """request (has id + method), notification (method, no id) or response (id only)."""
        if self.method is None:
            return "response"
        return "notification" if self.id is None else "request"


# Reuse one decoder and encoder: building a decoder/encoder is the slow part, decoding,encoding is fast.
_decoder = msgspec.json.Decoder(Envelope)
_encoder = msgspec.json.Encoder()


def peek(line: bytes) -> Envelope | None:
    """Decode just the envelope of one message. Returns None for malformed input."""
    try:
        return _decoder.decode(line)
    except (msgspec.DecodeError, msgspec.ValidationError):
        return None


def error_reply(id: int | str | None, code: int, message: str) -> bytes:
    """Encode a JSON-RPC error response  as one newline-terminated line."""
    return (
        _encoder.encode({"jsonrpc": "2.0", "id": id, "error": {"code": code, "message": message}})
        + b"\n"
    )


def with_id(env: Envelope, new_id: int | str | None) -> bytes:
    """Re-encode `env` with a different id, newline-terminated.
    params/result/error are copied as raw bytes, never parsed."""
    msg: dict = {"jsonrpc": env.jsonrpc, "id": new_id}
    if env.method is not None:
        msg["method"] = env.method
    for field in ("params", "result", "error"):
        raw = getattr(env, field)
        if raw:  # empty Raw means the field was absent, so skip it
            msg[field] = raw  # the encoder writes Raw bytes out as-is
    return _encoder.encode(msg) + b"\n"

def tool_error(id, text) -> bytes:
    """Encode a tool error response  as one newline-terminated line."""
    return (
        _encoder.encode({"jsonrpc": "2.0", "id": id,
        "result": {"content":[{"type":"text","text":text}],
        "isError":True}})
        + b"\n"
    )
