from mcpguard.jsonrpc import peek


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
