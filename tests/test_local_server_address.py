"""The Local server's address rule (#363): only this PC and the person's own
network, and the request always goes to the IP that passed the check."""

import pytest

from llm.providers import local_server as ls


@pytest.fixture(autouse=True)
def no_lookups(monkeypatch):
    def refuse(name, port):
        raise AssertionError(f"looked up {name}")

    monkeypatch.setattr(ls, "resolver", refuse)
    monkeypatch.setattr(ls, "OWN_PORTS", set())


@pytest.mark.parametrize("address, base", [
    ("127.0.0.1:1234", "http://127.0.0.1:1234/v1"),
    ("http://127.0.0.1:1234", "http://127.0.0.1:1234/v1"),
    ("http://127.0.0.1:1234/", "http://127.0.0.1:1234/v1"),
    ("http://127.0.0.1:11434/v1/", "http://127.0.0.1:11434/v1"),
    ("http://127.0.0.1:5001/api/v1?x=1#y", "http://127.0.0.1:5001/api/v1"),
    ("http://localhost:1234", "http://127.0.0.1:1234/v1"),
    ("http://LOCALHOST:1234", "http://127.0.0.1:1234/v1"),
    ("http://localhost.:1234", "http://127.0.0.1:1234/v1"),
    ("http://127.255.255.255:1", "http://127.255.255.255:1/v1"),
    ("http://10.0.0.5:1234", "http://10.0.0.5:1234/v1"),
    ("http://172.16.0.1:1234", "http://172.16.0.1:1234/v1"),
    ("http://172.31.255.254:1234", "http://172.31.255.254:1234/v1"),
    ("http://192.168.1.20:1234", "http://192.168.1.20:1234/v1"),
    ("http://[::1]:8080", "http://[::1]:8080/v1"),
    ("http://[::ffff:127.0.0.1]:8080", "http://127.0.0.1:8080/v1"),
    ("HTTP://127.0.0.1:1234", "http://127.0.0.1:1234/v1"),
])
def test_allowed(address, base):
    assert ls.server_base(address).base == base


@pytest.mark.parametrize("address", [
    "http://8.8.8.8:1234", "8.8.8.8:1234", "http://172.15.255.255:1234", "http://172.32.0.1:1234",
    "http://0.0.0.0:1234", "http://[::]:1234", "http://169.254.1.1:1234", "http://[::ffff:8.8.8.8]:1",
    "http://example.com:1234", "http://127.1:1234", "http://2130706433:1234", "http://0x7f000001:1234",
    "http://0177.0.0.1:1234", "http://[::127.0.0.1]:1234", "http://[64:ff9b::808:808]:1234",
    "http://[fe80::1%25eth0]:1234", "http://127.0.0.1.nip.io:1234", "http://127.0.0.1:1234@8.8.8.8",
    "http://user:pw@127.0.0.1:1234", "http://127.0.0.1\\@8.8.8.8:1234", "http://127.0.0.1:99999",
    "http://127.0.0.1:0", "http://127.0.0.1 :1234", "http://100.64.0.1:1234", "http://.local:1234",
])
def test_refused(address):
    with pytest.raises(ls.NotAllowed) as e:
        ls.server_base(address)
    assert str(e.value) == ls.NOT_ALLOWED


def test_fragment_trick_goes_to_the_checked_host_or_nowhere():
    # urlsplit reads the host before the "#": 8.8.8.8, which is refused.
    with pytest.raises(ls.NotAllowed):
        ls.server_base("http://8.8.8.8#@127.0.0.1")


def test_https_is_named_plainly():
    with pytest.raises(ls.NotAllowed) as e:
        ls.server_base("https://127.0.0.1:1234")
    assert str(e.value) == ls.NOT_HTTP


def test_empty_says_not_set_up():
    with pytest.raises(ls.NotAllowed) as e:
        ls.server_base("  ")
    assert str(e.value) == ls.NOT_SET_UP


def test_clips_kitty_own_port_refused_on_loopback_only(monkeypatch):
    monkeypatch.setattr(ls, "OWN_PORTS", {8765})
    with pytest.raises(ls.NotAllowed) as e:
        ls.server_base("http://127.0.0.1:8765")
    assert str(e.value) == ls.OWN_PORT
    with pytest.raises(ls.NotAllowed):
        ls.server_base("http://localhost:8765")
    assert ls.server_base("http://192.168.1.2:8765").port == 8765


def test_local_name_allowed_only_when_every_address_is_private(monkeypatch):
    answers = {"studio.local": ["192.168.1.20"], "mixed.local": ["192.168.1.20", "8.8.8.8"],
               "public.local": ["8.8.8.8"]}
    monkeypatch.setattr(ls, "resolver", lambda name, port: answers[name])
    target = ls.server_base("http://studio.local:1234")
    assert target.base == "http://192.168.1.20:1234/v1"
    assert target.host_header == "studio.local:1234"
    assert target.where == "studio.local:1234"
    for name in ("mixed.local", "public.local"):
        with pytest.raises(ls.NotAllowed):
            ls.server_base(f"http://{name}:1234")


def test_local_name_is_pinned_to_the_ip_that_passed(monkeypatch):
    # Private on the check; a second lookup would say public. The spec built
    # for the request carries the checked IP, so the second lookup never
    # decides where the request goes.
    answers = iter([["192.168.1.20"], ["8.8.8.8"]])
    monkeypatch.setattr(ls, "resolver", lambda name, port: next(answers))
    spec = ls.spec_for(ls.server_base("http://studio.local:1234"))
    assert spec.base_url == "http://192.168.1.20:1234/v1"
    assert spec.extra_headers() == {"Host": "studio.local:1234"}
    assert spec.local and spec.timeout == 600


def test_typed_text_never_reaches_the_url():
    spec = ls.spec_for(ls.server_base("http://localhost:1234"))
    assert spec.base_url == "http://127.0.0.1:1234/v1" and spec.extra_headers() == {}
