"""The wait after incorrect passwords on the web interface."""

import pytest

import PiFinder.server as server_module
from PiFinder.login_throttle import (
    FIRST_WAIT_SECONDS,
    FORGET_SECONDS,
    FREE_ATTEMPTS,
    LONGEST_WAIT_SECONDS,
    MAX_CLIENTS,
    LoginThrottle,
)

pytestmark = pytest.mark.unit


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def throttle(clock):
    return LoginThrottle(clock)


def fail(throttle, times, address="a"):
    for _attempt in range(times):
        assert throttle.start_attempt(address) == 0


def test_the_wait_starts_after_the_free_attempts(throttle, clock):
    fail(throttle, FREE_ATTEMPTS)
    assert throttle.start_attempt("a") == FIRST_WAIT_SECONDS
    clock.now += FIRST_WAIT_SECONDS
    assert throttle.start_attempt("a") == 0
    assert throttle.start_attempt("a") == 2 * FIRST_WAIT_SECONDS


def test_the_wait_has_a_maximum(throttle, clock):
    for _attempt in range(100):
        clock.now += LONGEST_WAIT_SECONDS
        assert throttle.start_attempt("a") == 0
    assert throttle.start_attempt("a") == LONGEST_WAIT_SECONDS


def test_other_clients_do_not_wait(throttle):
    fail(throttle, FREE_ATTEMPTS)
    assert throttle.start_attempt("a") > 0
    assert throttle.start_attempt("b") == 0


def test_a_correct_password_starts_again(throttle):
    fail(throttle, FREE_ATTEMPTS - 1)
    throttle.success("a")
    fail(throttle, FREE_ATTEMPTS)


def test_old_clients_are_forgotten(throttle, clock):
    fail(throttle, FREE_ATTEMPTS)
    clock.now += FORGET_SECONDS
    fail(throttle, 1, "b")
    assert list(throttle._clients) == ["b"]


def test_clients_are_bounded_in_size(throttle, clock):
    for i in range(MAX_CLIENTS + 10):
        clock.now += 0.01
        throttle.start_attempt(f"10.0.{i // 256}.{i % 256}")
    assert len(throttle._clients) == MAX_CLIENTS
    assert "10.0.0.0" not in throttle._clients


@pytest.fixture
def client(monkeypatch):
    checked = []
    shared = []

    def verify(_user, password):
        checked.append(password)
        return password == "right"

    monkeypatch.setattr(server_module.sys_utils, "verify_password", verify)
    monkeypatch.setattr(server_module.sys_utils, "sync_share_password", shared.append)
    server = server_module.Server()
    server.app.testing = True
    client = server.app.test_client()
    client.checked = checked
    client.shared = shared
    return client


def log_in(client, password):
    return client.post("/login", data={"password": password, "origin_url": "/tools"})


def test_the_login_page_refuses_a_client_that_must_wait(client):
    for _attempt in range(FREE_ATTEMPTS):
        assert log_in(client, "wrong").status_code == 200
    response = log_in(client, "right")
    assert response.status_code == 429
    assert 0 < int(response.headers["Retry-After"]) <= FIRST_WAIT_SECONDS
    assert "right" not in client.checked
    with client.session_transaction() as session:
        assert "authenticated" not in session


def test_a_correct_password_logs_in(client):
    assert log_in(client, "wrong").status_code == 200
    assert log_in(client, "right").status_code == 302
    with client.session_transaction() as session:
        assert session["authenticated"]


def test_only_a_correct_password_goes_to_the_share(client):
    log_in(client, "wrong")
    assert client.shared == []
    log_in(client, "right")
    assert client.shared == ["right"]


@pytest.mark.parametrize("old_default", [True, False])
def test_the_login_page_names_the_default_only_on_old_devices(
    client, monkeypatch, old_default
):
    monkeypatch.setattr(
        server_module.sys_utils, "has_default_password_hint", lambda: old_default
    )
    page = client.get("/login").get_data(as_text=True)
    assert ("solveit" in page) is old_default
    assert ("Start &gt; Connect" in page) is not old_default


@pytest.mark.parametrize(
    "bad_url", ["https://evil.example", "//evil.example/path", "/\\evil.example"]
)
def test_login_rejects_external_redirects(client, bad_url):
    response = client.post("/login", data={"password": "right", "origin_url": bad_url})
    assert response.status_code == 302
    assert response.headers["Location"] == "/"


def test_pwchange_is_throttled(client, monkeypatch):
    monkeypatch.setattr(
        server_module.sys_utils,
        "change_password",
        lambda _user, current, _new: current == "right",
    )
    with client.session_transaction() as session:
        session["authenticated"] = True
    for _attempt in range(FREE_ATTEMPTS):
        resp = client.post(
            "/tools/pwchange",
            data={
                "current_password": "wrong",
                "new_passworda": "newpw",
                "new_passwordb": "newpw",
            },
        )
        assert resp.status_code == 200
    resp = client.post(
        "/tools/pwchange",
        data={
            "current_password": "right",
            "new_passworda": "newpw",
            "new_passwordb": "newpw",
        },
    )
    assert resp.status_code == 429
    assert int(resp.headers["Retry-After"]) > 0
