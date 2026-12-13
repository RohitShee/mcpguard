import json

import pytest

from mcpguard.jsonrpc import (
    POLICY_DENIED,
    RATE_LIMITED,
    UPSTREAM_UNAVAILABLE,
    error_reply,
    peek,
    with_id,
    tool_error
)


def test_request_with_params_keeps_params_raw():
    env = peek(b'{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"echo"}}')
    assert env is not None
    assert env.kind == "request"
    assert env.method == "tools/call"
    assert bytes(env.params) == b'{"name":"echo"}'  # untouched bytes, never parsed


def test_notification_has_no_id():
    env = peek(b'{"jsonrpc":"2.0","method":"notifications/initialized"}')
    assert env is not None and env.kind == "notification"
    assert not env.params  # absent field -> empty Raw


def test_response():
    env = peek(b'{"jsonrpc":"2.0","id":"a1","result":{"tools":[]}}')
    assert env is not None and env.kind == "response" and env.id == "a1"


def test_malformed_returns_none():
    assert peek(b"not json") is None
    assert peek(b'{"id": [1, 2]}') is None  # id must be int, str or null


# ---------- error_reply ----------


def _one_line(out: bytes) -> dict:
    """Every message Guard writes must be valid JSON ending in exactly one newline."""
    assert out.endswith(b"\n")
    assert out.count(b"\n") == 1
    return json.loads(out)


@pytest.mark.parametrize("msg_id", [7, "abc-123", 0])
def test_error_reply_shape(msg_id):
    msg = _one_line(error_reply(msg_id, POLICY_DENIED, "denied by rule #2"))
    assert msg == {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32001, "message": "denied by rule #2"},
    }


def test_error_reply_null_id():
    # JSON-RPC answers an unparseable request with id null, so None must survive.
    msg = _one_line(error_reply(None, UPSTREAM_UNAVAILABLE, "server down"))
    assert msg["id"] is None and "id" in msg


def test_error_reply_escapes_message():
    # Quotes, newlines and unicode in a message must not break the one-line framing.
    msg = _one_line(error_reply(1, RATE_LIMITED, 'too "fast"\nslow down ✋'))
    assert msg["error"]["message"] == 'too "fast"\nslow down ✋'


def test_error_codes_are_in_the_application_range():
    for code in (POLICY_DENIED, RATE_LIMITED, UPSTREAM_UNAVAILABLE):
        assert -32099 <= code <= -32000
    assert len({POLICY_DENIED, RATE_LIMITED, UPSTREAM_UNAVAILABLE}) == 3


# ---------- with_id ----------


def test_with_id_keeps_params_bytes_identical():
    params = b'{"b": 1,  "a":[1,2]}'  # odd spacing + key order on purpose
    env = peek(b'{"jsonrpc":"2.0","id":7,"method":"tools/call","params":' + params + b"}")
    out = with_id(env, 99)
    assert params in out  # byte-for-byte: proves params was never parsed
    msg = _one_line(out)
    assert msg["id"] == 99 and msg["method"] == "tools/call"


def test_with_id_on_response_keeps_result():
    result = b'{"content":[{"type":"text","text":"hi"}],"isError":false}'
    env = peek(b'{"jsonrpc":"2.0","id":99,"result":' + result + b"}")
    out = with_id(env, "client-7")
    assert result in out
    msg = _one_line(out)
    assert msg["id"] == "client-7" and "method" not in msg and "error" not in msg


def test_with_id_on_error_response_keeps_error():
    error = b'{"code":-32601,"message":"Method not found"}'
    env = peek(b'{"jsonrpc":"2.0","id":3,"error":' + error + b"}")
    out = with_id(env, 1)
    assert error in out
    assert _one_line(out)["error"]["code"] == -32601


def test_with_id_request_without_params_is_valid_json():
    # The trap: an absent field is an empty Raw. Encoded blindly it becomes `"params":}`.
    env = peek(b'{"jsonrpc":"2.0","id":2,"method":"tools/list"}')
    msg = _one_line(with_id(env, 5))
    assert msg == {"jsonrpc": "2.0", "id": 5, "method": "tools/list"}


def test_with_id_keeps_jsonrpc_field():
    # A plausible "optimisation" (msgspec omit_defaults) silently drops "jsonrpc":"2.0".
    env = peek(b'{"jsonrpc":"2.0","id":1,"method":"ping"}')
    assert _one_line(with_id(env, 2))["jsonrpc"] == "2.0"


def test_with_id_round_trip():
    # Remap on the way out, map back on the way in: the original message comes back.
    original = b'{"jsonrpc":"2.0","id":"abc","method":"tools/call","params":{"name":"echo"}}'
    out = with_id(peek(with_id(peek(original), 1001)), "abc")
    assert json.loads(out) == json.loads(original)

#----------tool_error-------------

def test_tool_error_shape():
    msg = _one_line(tool_error(7, "Blocked by policy: writes only under /sandbox"))
    assert msg == {
        "jsonrpc": "2.0",
        "id": 7,
        "result": {
            "content": [{"type": "text", "text": "Blocked by policy: writes only under /sandbox"}],
            "isError": True,
        },
    }


def test_tool_error_escapes_text():
    msg = _one_line(tool_error("a1", 'path "/etc/hosts"\nis outside /sandbox ✋'))
    assert msg["result"]["content"][0]["text"] == 'path "/etc/hosts"\nis outside /sandbox ✋'
