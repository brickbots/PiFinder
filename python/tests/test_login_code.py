"""The code in the QR code of the Web Login screen, and the login with it."""

import pytest

import PiFinder.server as server_module
from PiFinder import login_code
from PiFinder.login_code import CODE_SECONDS, RENEW_SECONDS
from PiFinder.login_throttle import FREE_ATTEMPTS

pytestmark = pytest.mark.unit

NOW = 1000.0


def test_a_new_code_is_valid_and_random():
    code = login_code.new_code(NOW)
    assert login_code.is_valid(code, code[0], NOW)
    assert len(code[0]) >= 16
    assert login_code.new_code(NOW)[0] != code[0]


def test_an_old_or_wrong_code_is_not_valid():
    code = login_code.new_code(NOW)
    assert not login_code.is_valid(code, code[0], NOW + CODE_SECONDS)
    assert not login_code.is_valid(code, code[0] + "x", NOW)
    assert not login_code.is_valid(code, "", NOW)
    assert not login_code.is_valid(None, code[0], NOW)
    # The clock went back: a code must not be valid for longer.
    assert not login_code.is_valid(code, code[0], NOW - 1)


def test_renewal():
    code = login_code.new_code(NOW)
    assert login_code.needs_renewal(None, NOW)
    assert not login_code.needs_renewal(code, NOW)
    assert not login_code.needs_renewal(code, NOW + CODE_SECONDS - RENEW_SECONDS)
    assert login_code.needs_renewal(code, NOW + CODE_SECONDS - RENEW_SECONDS + 1)
    assert login_code.needs_renewal(code, NOW - 1)


def test_the_link():
    assert (
        login_code.login_url("10.10.10.1", ("abc", NOW))
        == "http://10.10.10.1/login?code=abc"
    )


@pytest.fixture
def web():
    server = server_module.Server()
    server.app.testing = True
    return server.app.test_client(), server.shared_state


def authenticated(client):
    with client.session_transaction() as session:
        return session.get("authenticated", False)


def test_the_code_logs_in(web):
    client, state = web
    code = login_code.new_code(server_module.time.time())
    state.set_login_code(code)
    response = client.get(f"/login?code={code[0]}")
    assert response.status_code == 302
    assert response.headers["Location"] == "/"
    assert authenticated(client)


def test_an_old_code_does_not_log_in(web):
    client, state = web
    code = login_code.new_code(server_module.time.time() - CODE_SECONDS)
    state.set_login_code(code)
    page = client.get(f"/login?code={code[0]}").get_data(as_text=True)
    assert "too old" in page
    assert not authenticated(client)


def test_wrong_codes_must_wait(web):
    client, state = web
    state.set_login_code(login_code.new_code(server_module.time.time()))
    for _attempt in range(FREE_ATTEMPTS):
        assert client.get("/login?code=wrong").status_code == 200
    assert client.get("/login?code=wrong").status_code == 429
    assert not authenticated(client)
