"""Lazy JSON-RPC decoding.

Guard only needs a few fields of each message (id, method, and later the tool name).
`msgspec.Raw` keeps `params` / `result` / `error` as untouched bytes, so the big parts of
a message (file contents, search results) are never parsed. This is the main speed trick.
"""

from __future__ import annotations

import msgspec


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


# Reuse one decoder: building a decoder is the slow part, decoding is fast.
_decoder = msgspec.json.Decoder(Envelope)


def peek(line: bytes) -> Envelope | None:
    """Decode just the envelope of one message. Returns None for malformed input."""
    try:
        return _decoder.decode(line)
    except (msgspec.DecodeError, msgspec.ValidationError):
        return None
