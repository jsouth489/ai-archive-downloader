"""The app answers only this computer unless network access is turned on.

The Host header is the caller's own words, so a caller on the network could send
``Host: localhost``. The guard now checks the connection's address instead.
"""

from fastapi.testclient import TestClient

from app.cli import check_host, network_warning
from app.main import create_app
from app.security import client_problem, default_gateway, parse_networks, trusted_client_networks
from tests.conftest import AUTH, make_config


def _client(app, address):
    return TestClient(app, headers=AUTH, client=(address, 50000))


def test_a_network_caller_with_a_local_host_header_is_refused(tmp_path):
    app = create_app(make_config(tmp_path))
    with _client(app, "192.168.1.50") as client:
        page = client.get("/")
        assert page.status_code == 403
        assert "only answers the computer it runs on" in page.json()["detail"]
        assert client.get("/api/snapshot").status_code == 403


def test_this_computer_is_answered(tmp_path):
    app = create_app(make_config(tmp_path))
    for address in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
        with _client(app, address) as client:
            assert client.get("/api/snapshot").status_code == 200


def test_network_access_turned_on_answers_others(tmp_path):
    app = create_app(make_config(tmp_path, allow_network=True))
    with _client(app, "192.168.1.50") as client:
        assert client.get("/api/snapshot").status_code == 200


def test_a_trusted_gateway_is_answered_and_its_neighbours_are_not(tmp_path):
    app = create_app(make_config(tmp_path, trusted_clients=("172.17.0.1",)))
    with _client(app, "172.17.0.1") as client:
        assert client.get("/api/snapshot").status_code == 200
    with _client(app, "172.17.0.5") as client:
        assert client.get("/api/snapshot").status_code == 403


def test_a_proxied_request_is_refused_while_network_access_is_off():
    assert client_problem("127.0.0.1", {"x-forwarded-for": "10.0.0.9"}, allow_network=False)
    assert client_problem("127.0.0.1", {"x-forwarded-for": "10.0.0.9"}, allow_network=True) is None


def test_bad_trusted_entries_are_ignored():
    assert parse_networks(["not-an-address", "", "10.0.0.0/8"]) == parse_networks(["10.0.0.0/8"])


def test_gateway_is_read_from_the_route_table(tmp_path):
    table = tmp_path / "route"
    table.write_text(
        "Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\n"
        "eth0\t00000000\t010011AC\t0003\t0\t0\t0\t00000000\n"
        "eth0\t000011AC\t00000000\t0001\t0\t0\t0\t0000FFFF\n",
        encoding="ascii",
    )
    assert default_gateway(str(table)) == "172.17.0.1"
    assert default_gateway(str(tmp_path / "missing")) is None


def test_trusted_clients_env_takes_addresses(monkeypatch):
    nets = trusted_client_networks({"AI_ARCHIVE_TRUSTED_CLIENTS": "10.1.2.3, 192.168.0.0/24"})
    assert len(nets) == 2


def test_the_launcher_lets_a_container_listen_widely_only_with_trusted_callers():
    assert check_host("0.0.0.0", False, {"AI_ARCHIVE_TRUSTED_CLIENTS": "gateway"}) == "0.0.0.0"
    try:
        check_host("0.0.0.0", False, {})
    except Exception as exc:  # noqa: BLE001
        assert "Refusing" in str(exc)
    else:
        raise AssertionError("expected a refusal")


def test_no_network_warning_when_only_trusted_callers_are_answered(tmp_path):
    assert network_warning("0.0.0.0", tmp_path, allow_network=False) is None


def test_dockerfile_starts_through_the_launcher_with_the_tools():
    from app.main import ROOT

    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert '"uvicorn"' not in text and '"-m", "app"' in text
    for tool in ("git-lfs", "aria2", "par2", "tzdata"):
        assert tool in text
    assert "AI_ARCHIVE_TRUSTED_CLIENTS=gateway" in text
