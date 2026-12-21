import ipaddress
import json
import os

import pytest

import google_sync as gs

N = ipaddress.ip_network
REAL_FETCH = gs.fetch_json


def doc(*prefixes, token="1"):
    entries = [{"ipv6Prefix": p} if ":" in p else {"ipv4Prefix": p} for p in prefixes]
    return {"syncToken": token, "creationTime": "2026-12-21T00:00:00", "prefixes": entries}


def strs(nets):
    return [str(n) for n in nets]


# --- subtraction ---

def test_disjoint_cloud_changes_nothing():
    assert strs(gs.subtract([N("8.8.4.0/24")], [N("34.0.0.0/15")])) == ["8.8.4.0/24"]


def test_cloud_inside_goog_is_cut_out():
    assert strs(gs.subtract([N("34.0.0.0/15")], [N("34.1.0.0/16")])) == ["34.0.0.0/16"]


def test_goog_inside_cloud_is_dropped():
    assert gs.subtract([N("34.1.2.0/24")], [N("34.0.0.0/15")]) == []


def test_equal_ranges_drop():
    assert gs.subtract([N("35.190.0.0/17")], [N("35.190.0.0/17")]) == []


def test_several_cloud_holes_in_one_range():
    out = gs.subtract([N("34.0.0.0/22")], [N("34.0.0.0/24"), N("34.0.2.0/24")])
    assert strs(out) == ["34.0.1.0/24", "34.0.3.0/24"]


def test_result_has_no_address_from_cloud_and_covers_rest():
    goog = [N("34.0.0.0/16"), N("142.250.0.0/15")]
    cloud = [N("34.0.128.0/17"), N("34.0.4.0/22"), N("142.251.10.0/24")]
    out = gs.subtract(goog, cloud)
    for a in ("34.0.4.1", "34.0.200.1", "142.251.10.7"):
        assert not any(ipaddress.ip_address(a) in n for n in out)
    for a in ("34.0.0.1", "34.0.127.255", "142.250.0.1", "142.251.11.1"):
        assert any(ipaddress.ip_address(a) in n for n in out)
    # same number of addresses as goog minus cloud
    assert sum(n.num_addresses for n in out) == 2**16 + 2**17 - 2**15 - 2**10 - 2**8


def test_ipv6_and_ipv4_kept_separate_and_ipv4_first():
    out = gs.subtract([N("2001:4860::/32"), N("8.8.8.0/24")], [N("2001:4860:1::/48")])
    assert out[0].version == 4 and all(n.version == 6 for n in out[1:])
    assert not any(ipaddress.ip_address("2001:4860:1::1") in n for n in out)


def test_adjacent_results_are_collapsed():
    assert strs(gs.subtract([N("8.8.4.0/24"), N("8.8.5.0/24")], [])) == ["8.8.4.0/23"]


# --- parsing ---

def test_parse_valid():
    nets, skipped = gs.parse_prefixes(doc("8.8.8.0/24", "2001:4860::/32"), "x")
    assert strs(nets) == ["8.8.8.0/24", "2001:4860::/32"] and skipped == 0


def test_parse_entry_with_both_keys_uses_both():
    d = {"syncToken": "1", "creationTime": "t",
         "prefixes": [{"ipv4Prefix": "8.8.8.0/24", "ipv6Prefix": "2001:4860::/32"}]}
    nets, _ = gs.parse_prefixes(d, "x")
    assert strs(nets) == ["8.8.8.0/24", "2001:4860::/32"]


@pytest.mark.parametrize("bad_entry", ["8.8.8.0/24", None, 5, ["8.8.8.0/24"]])
def test_parse_rejects_non_object_entry_next_to_valid_one(bad_entry):
    d = doc("8.8.4.0/24")
    d["prefixes"].append(bad_entry)
    with pytest.raises(gs.ListError):
        gs.parse_prefixes(d, "x")


def test_run_reports_skipped_entries(env):
    tmp, docs = env
    g = doc("8.8.8.0/24")
    g["prefixes"] += [{"service": "a"}, {"service": "b"}]
    c = doc("34.0.0.0/15")
    c["prefixes"].append({"scope": "x"})
    docs[gs.GOOG_URL], docs[gs.CLOUD_URL] = g, c
    assert gs.run() == 0
    st = status(tmp)
    assert st["skipped_entries"] == 3 and st["goog_prefixes"] == 1 and st["cloud_prefixes"] == 1


def test_parse_entry_without_prefix_is_skipped_and_counted():
    d = doc("8.8.8.0/24")
    d["prefixes"].append({"service": "Google Cloud", "scope": "x"})
    nets, skipped = gs.parse_prefixes(d, "x")
    assert strs(nets) == ["8.8.8.0/24"] and skipped == 1


@pytest.mark.parametrize("bad", [
    None, [], {}, {"prefixes": []},                                   # no list / empty / no tokens
    {"syncToken": "1", "creationTime": "t", "prefixes": []},          # empty list
    {"prefixes": [{"ipv4Prefix": "8.8.8.0/24"}]},                     # no syncToken
    doc("8.8.8.1/24"),                                                # host bits set
    doc("not-an-ip"),
    doc("10.0.0.0/8"),                                                # not global
    {"syncToken": "1", "creationTime": "t", "prefixes": [{"service": "x"}]},   # only entries without a prefix
    {"syncToken": "1", "creationTime": "t", "prefixes": [{"ipv4Prefix": "2001:4860::/32"}]},  # wrong family
    {"syncToken": "1", "creationTime": "t", "prefixes": [{"ipv6Prefix": "8.8.8.0/24"}]},
    {"syncToken": "1", "creationTime": "t", "prefixes": [{"ipv4Prefix": ""}]},
    {"syncToken": "1", "creationTime": "t", "prefixes": [{"ipv4Prefix": None}]},
    {"syncToken": "1", "creationTime": "t", "prefixes": ["8.8.8.0/24"]},
    {"syncToken": "1", "creationTime": "t", "prefixes": [{"ipv4Prefix": 134744064}]},   # number, not a string
])
def test_parse_rejects(bad):
    with pytest.raises(gs.ListError):
        gs.parse_prefixes(bad, "x")


# --- full run ---

@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(gs, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(gs, "LIST_DIR", str(tmp_path / "lists"))
    monkeypatch.setattr(gs, "LIST_FILE", str(tmp_path / "lists" / "google-service-ip-ranges.txt"))
    monkeypatch.setattr(gs, "STATUS_FILE", str(tmp_path / "status.json"))
    docs = {}
    monkeypatch.setattr(gs, "fetch_json", lambda url, **k: docs[url] if not isinstance(docs[url], Exception) else (_ for _ in ()).throw(docs[url]))
    return tmp_path, docs


def status(tmp):
    return json.loads((tmp / "status.json").read_text())


def test_run_writes_list_and_status(env):
    tmp, docs = env
    docs[gs.GOOG_URL] = doc("34.0.0.0/15", "2001:4860::/32")
    docs[gs.CLOUD_URL] = doc("34.1.0.0/16")
    assert gs.run() == 0
    assert (tmp / "lists" / "google-service-ip-ranges.txt").read_text() == "34.0.0.0/16\n2001:4860::/32\n"
    st = status(tmp)
    assert st["ok"] and st["entries"] == 2 and st["ipv4"] == 1 and st["ipv6"] == 1 and st["changed"]
    assert st["skipped_entries"] == 0 and st["error"] is None


def test_unchanged_list_is_not_rewritten(env):
    tmp, docs = env
    docs[gs.GOOG_URL], docs[gs.CLOUD_URL] = doc("8.8.8.0/24"), doc("34.0.0.0/15")
    gs.run()
    lst = tmp / "lists" / "google-service-ip-ranges.txt"
    os.utime(lst, (1, 1))
    assert gs.run() == 0
    assert os.path.getmtime(lst) == 1 and status(tmp)["changed"] is False


@pytest.mark.parametrize("which,value", [
    ("goog", gs.ListError("download failed")),
    ("cloud", gs.ListError("download failed")),
    ("goog", {"prefixes": []}),
    ("cloud", doc("bad")),
])
def test_failure_keeps_existing_list(env, which, value):
    tmp, docs = env
    docs[gs.GOOG_URL], docs[gs.CLOUD_URL] = doc("8.8.8.0/24"), doc("34.0.0.0/15")
    gs.run()
    first_ok = status(tmp)["last_success"]
    docs[gs.GOOG_URL if which == "goog" else gs.CLOUD_URL] = value
    assert gs.run() == 1
    assert (tmp / "lists" / "google-service-ip-ranges.txt").read_text() == "8.8.8.0/24\n"
    st = status(tmp)
    assert st["ok"] is False and st["error"] and st["last_success"] == first_ok


def test_empty_result_is_rejected(env):
    tmp, docs = env
    docs[gs.GOOG_URL], docs[gs.CLOUD_URL] = doc("8.8.8.0/24"), doc("34.0.0.0/15")
    gs.run()
    docs[gs.CLOUD_URL] = doc("8.0.0.0/8")          # cloud covers all of goog
    assert gs.run() == 1
    assert (tmp / "lists" / "google-service-ip-ranges.txt").read_text() == "8.8.8.0/24\n"


def test_first_run_failure_creates_no_list(env):
    tmp, docs = env
    docs[gs.GOOG_URL], docs[gs.CLOUD_URL] = gs.ListError("down"), doc("34.0.0.0/15")
    assert gs.run() == 1
    assert not (tmp / "lists" / "google-service-ip-ranges.txt").exists() and status(tmp)["last_success"] is None


# --- download over real HTTP (local test server) ---

import http.server
import threading


@pytest.fixture
def http_server():
    routes = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            r = routes.get(self.path, (404, b"no"))
            code, body = r() if callable(r) else r
            self.send_response(code)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}", routes
    srv.shutdown()


def test_fetch_ok(http_server):
    base, routes = http_server
    routes["/g"] = (200, json.dumps(doc("8.8.8.0/24")).encode())
    assert gs.fetch_json(base + "/g", retries=0)["prefixes"]


@pytest.mark.parametrize("code,body", [(404, b"x"), (200, b"not json"), (500, b"x")])
def test_fetch_errors(http_server, code, body):
    base, routes = http_server
    routes["/g"] = (code, body)
    with pytest.raises(gs.ListError):
        gs.fetch_json(base + "/g", retries=1, backoff=0)


def test_fetch_too_large(http_server, monkeypatch):
    base, routes = http_server
    monkeypatch.setattr(gs, "MAX_BYTES", 10)
    routes["/g"] = (200, b"x" * 50)
    with pytest.raises(gs.ListError, match="larger"):
        gs.fetch_json(base + "/g", retries=0)


def test_fetch_retries_then_succeeds(http_server):
    base, routes = http_server
    ok = (200, json.dumps(doc("8.8.8.0/24")).encode())
    seq = [(503, b"x"), ok]

    routes["/g"] = lambda: seq.pop(0)
    assert gs.fetch_json(base + "/g", retries=1, backoff=0)["prefixes"]
    assert seq == []


def test_end_to_end_over_http(env, http_server, monkeypatch):
    tmp, _ = env
    base, routes = http_server
    monkeypatch.setattr(gs, "fetch_json", REAL_FETCH)
    monkeypatch.setattr(gs, "GOOG_URL", base + "/goog.json")
    monkeypatch.setattr(gs, "CLOUD_URL", base + "/cloud.json")
    routes["/goog.json"] = (200, json.dumps(doc("34.0.0.0/15", "8.8.8.0/24")).encode())
    routes["/cloud.json"] = (200, json.dumps(doc("34.1.0.0/16")).encode())
    assert gs.run() == 0
    assert (tmp / "lists" / "google-service-ip-ranges.txt").read_text() == "8.8.8.0/24\n34.0.0.0/16\n"


def test_fetch_incomplete_read_is_retried(monkeypatch):
    import http.client
    calls = {"n": 0}

    class R:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n):
            return json.dumps(doc("8.8.8.0/24")).encode()

    def fake_open(req, timeout):
        calls["n"] += 1
        if calls["n"] == 1:
            raise http.client.IncompleteRead(b"partial")
        return R()
    monkeypatch.setattr(gs.urllib.request, "urlopen", fake_open)
    assert gs.fetch_json("http://x/g", retries=1, backoff=0)["prefixes"]
    assert calls["n"] == 2


def test_fetch_incomplete_read_gives_up_as_list_error(monkeypatch):
    import http.client

    def fake_open(req, timeout):
        raise http.client.IncompleteRead(b"partial")
    monkeypatch.setattr(gs.urllib.request, "urlopen", fake_open)
    with pytest.raises(gs.ListError, match="download failed"):
        gs.fetch_json("http://x/g", retries=1, backoff=0)


def test_unexpected_error_is_recorded_and_list_kept(env, monkeypatch):
    tmp, docs = env
    docs[gs.GOOG_URL], docs[gs.CLOUD_URL] = doc("8.8.8.0/24"), doc("34.0.0.0/15")
    gs.run()

    def boom(*a):
        raise RuntimeError("bug")
    monkeypatch.setattr(gs, "subtract", boom)
    assert gs.run() == 1
    st = status(tmp)
    assert st["ok"] is False and "RuntimeError: bug" in st["error"]
    assert (tmp / "lists" / "google-service-ip-ranges.txt").read_text() == "8.8.8.0/24\n"


def test_corrupt_status_file_does_not_break_run(env):
    tmp, docs = env
    (tmp / "status.json").write_text("[1, 2")
    docs[gs.GOOG_URL], docs[gs.CLOUD_URL] = doc("8.8.8.0/24"), doc("34.0.0.0/15")
    assert gs.run() == 0 and status(tmp)["ok"] is True


def test_non_dict_status_file_does_not_break_run(env):
    tmp, docs = env
    (tmp / "status.json").write_text("[1, 2]")
    docs[gs.GOOG_URL], docs[gs.CLOUD_URL] = doc("8.8.8.0/24"), doc("34.0.0.0/15")
    assert gs.run() == 0


def test_stop_signal_exits_cleanly():
    with pytest.raises(SystemExit) as e:
        gs._stop(15, None)
    assert e.value.code == 0


def test_loop_survives_a_failed_run(monkeypatch):
    calls = []
    monkeypatch.setattr(gs, "SYNC_INTERVAL_MINUTES", 1)
    monkeypatch.setattr(gs.signal, "signal", lambda *a: None)

    def fake_run():
        calls.append(1)
        return 1

    def fake_sleep(sec):
        assert sec == 60
        if len(calls) >= 3:
            raise KeyboardInterrupt
    monkeypatch.setattr(gs, "run", fake_run)
    monkeypatch.setattr(gs.time, "sleep", fake_sleep)
    with pytest.raises(KeyboardInterrupt):
        gs.main()
    assert len(calls) == 3
