"""ページを取る係。取ってよい先、取らない先、文の取り出し。ネットワークには、つながない(通信の所を差し替える)。"""
import pytest

from conftest import SAMPLE
from draft_flow.fetch import FetchRefused, Reply, check_url, fetch, to_text
from draft_flow.flowrules import FlowRules

HTML = (SAMPLE / "site" / "unit-bath.html").read_bytes()


def rules(**kw) -> FlowRules:
    base = dict(ai_command=("claude",), researcher_model="m", writer_model="m", ai_timeout=5, max_rounds=3, max_runs_per_day=3,
                hosts=("maker.example",), allow_local=False, max_pages=3, max_bytes=100_000, fetch_timeout=5, max_source_chars=60_000)
    base.update(kw)
    return FlowRules(**base)


def public(host):
    return ["93.184.216.34"]


def ok_transport(url, address, timeout, max_bytes):
    return Reply(200, "text/html; charset=utf-8", "", HTML, False)


def refused(url, r=None, resolve=public, transport=ok_transport) -> str:
    with pytest.raises(FetchRefused) as e:
        fetch(url, r or rules(), transport, resolve)
    return e.value.kind


def test_fetch_ok_and_text():
    page = fetch("https://maker.example/unit-bath.html", rules(), ok_transport, public)
    assert "4時間後の湯温の低下が2.5度以内です。" in page.text
    assert "ご注文から工場の出荷まで、約3週間です。" in page.text
    # 表示されない所(script、style、head)の文は、資料にしない
    assert "10時間" not in page.text and "font-family" not in page.text and "製品のご案内" not in page.text
    assert len(page.sha256) == 64


def test_subdomain_allowed_but_lookalike_refused():
    fetch("https://www.maker.example/a", rules(), ok_transport, public)
    assert refused("https://maker.example.evil.example/a") == "host"
    assert refused("https://evilmaker.example/a") == "host"
    assert refused("https://other.example/a") == "host"


@pytest.mark.parametrize("url,kind", [
    ("http://maker.example/a", "scheme"),
    ("ftp://maker.example/a", "scheme"),
    ("file:///etc/passwd", "scheme"),
    ("https://user@maker.example/a", "bad_url"),
    ("https://maker.example:8443/a", "port"),
    ("https://maker.example;.evil.example/a", "bad_url"),
    ("https:///a", "bad_url"),
])
def test_refused_urls(url, kind):
    assert refused(url) == kind


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "::1", "fd00::1", "0.0.0.0"])
def test_private_address_refused(address):
    # 名前は許した所でも、指している番地が社内なら開かない
    assert refused("https://maker.example/a", resolve=lambda h: [address]) == "private"
    assert refused("https://maker.example/a", resolve=lambda h: ["93.184.216.34", address]) == "private"


def test_dns_failure():
    def boom(host):
        raise OSError("no such host")
    assert refused("https://maker.example/a", resolve=boom) == "dns"
    assert refused("https://maker.example/a", resolve=lambda h: []) == "dns"


def test_redirect_is_rechecked():
    def to_other(url, address, timeout, max_bytes):
        return Reply(302, "", "https://other.example/x", b"", False)
    assert refused("https://maker.example/a", transport=to_other) == "host"

    def to_http(url, address, timeout, max_bytes):
        return Reply(301, "", "http://maker.example/x", b"", False)
    assert refused("https://maker.example/a", transport=to_http) == "scheme"

    def loop(url, address, timeout, max_bytes):
        return Reply(302, "", "/again", b"", False)
    assert refused("https://maker.example/a", transport=loop) == "redirect"

    seen = []
    def once(url, address, timeout, max_bytes):
        seen.append(url)
        return Reply(302, "", "/b", b"", False) if len(seen) == 1 else Reply(200, "text/html", "", HTML, False)
    page = fetch("https://maker.example/a", rules(), once, public)
    assert page.url == "https://maker.example/b" and seen == ["https://maker.example/a", "https://maker.example/b"]


def test_redirect_to_private_address_refused():
    def to_internal(url, address, timeout, max_bytes):
        return Reply(302, "", "https://inner.maker.example/x", b"", False)
    resolve = lambda h: ["10.0.0.9"] if h.startswith("inner") else ["93.184.216.34"]
    assert refused("https://maker.example/a", transport=to_internal, resolve=resolve) == "private"


def test_size_type_status():
    assert refused("https://maker.example/a", transport=lambda u, a, t, m: Reply(200, "text/html", "", b"x", True)) == "too_big"
    assert refused("https://maker.example/a", transport=lambda u, a, t, m: Reply(200, "application/pdf", "", b"%PDF", False)) == "type"
    assert refused("https://maker.example/a", transport=lambda u, a, t, m: Reply(200, "", "", b"x", False)) == "type"
    assert refused("https://maker.example/a", transport=lambda u, a, t, m: Reply(404, "text/html", "", b"", False)) == "status"

    def down(url, address, timeout, max_bytes):
        raise OSError("connection reset")
    assert refused("https://maker.example/a", transport=down) == "network"


def test_allow_local_is_for_samples_only():
    r = rules(hosts=("127.0.0.1",), allow_local=True)
    page = fetch("http://127.0.0.1:8765/unit-bath.html", r, ok_transport, public)
    assert "約3週間" in page.text
    # allow_local でも、決まりに無い名前は開かない
    assert refused("http://localhost:8765/a", r) == "host"
    # allow_local が false なら、自分の機械は開かない
    assert refused("http://127.0.0.1:8765/a", rules(hosts=("127.0.0.1",))) == "scheme"
    assert refused("https://127.0.0.1/a", rules(hosts=("127.0.0.1",)), resolve=lambda h: ["127.0.0.1"]) == "private"


def test_to_text_charset_and_plain():
    assert to_text("数は3です。".encode("shift_jis"), "text/html; charset=Shift_JIS").strip() == "数は3です。"
    assert to_text(b'<meta charset="euc-jp">' + "保証は2年".encode("euc-jp"), "text/html").strip() == "保証は2年"
    assert to_text("a\n\n  b  \n".encode(), "text/plain") == "a\nb\n"
    assert to_text(b"<p>x</p><!-- hidden 99 --><template>77</template><p>y</p>", "text/html") == "x\ny\n"
    # 知らない文字コードの名前でも、止まらない
    assert "x" in to_text(b"<p>x</p>", "text/html; charset=no-such-code")


# --- 別の読み手(6回目)が見つけた抜け

@pytest.mark.parametrize("html", [
    "<noscript></style>製品の保証は10年です。</noscript>",
    "<template></script>製品の保証は10年です。</template>",
    "<head></object><title>製品の保証は10年です。</title></head>",
    "<datalist><option>製品の保証は10年です。</option></datalist>",
    "<p hidden>製品の保証は10年です。</p>",
    '<p style="display:none">製品の保証は10年です。</p>',
    '<span style="font-size:0">製品の保証は10年です。</span>',
    '<div aria-hidden="true">製品の保証は10年です。</div>',
])
def test_hidden_text_is_not_taken(html):
    try:
        text = to_text(("<body><p>見える文。</p>" + html + "</body>").encode("utf-8"), "text/html")
    except FetchRefused as e:
        assert e.kind == "odd_html"   # 開いていない script・style の閉じが在るページは、ページごと資料にしない
        return
    assert "10年" not in text


def test_stray_script_close_refuses_the_page():
    with pytest.raises(FetchRefused) as e:
        to_text("<script><!--<script></script>製品の保証は10年です。</script>".encode("utf-8"), "text/html")
    assert e.value.kind == "odd_html"


def test_tags_never_join_digits():
    text = to_text("<p>保証は1<hr>0年です。</p><main>全部で1</main><aside>0年です。</aside><p>1<b>0</b>年</p>".encode("utf-8"), "text/html")
    assert "10年" not in text
    assert "102" not in to_text("<p>型番は10²です。①0年。</p>".encode("utf-8"), "text/html") and "10年" not in to_text("<p>①0年。</p>".encode("utf-8"), "text/html")


@pytest.mark.parametrize("ct, body", [
    ("text/html; charset=utf-7", b"<p>+iP1UwTBuT92KPDBv-10+XnQwZzBZMAI-</p>"),
    ("text/html; charset=unicode_escape", b"<p>\\u88fd\\u54c1</p>"),
    ("text/html; charset=undefined", b"<p>abc</p>"),
    ("text/html; charset=idna", b"<p>abc</p>"),
    ("text/html", b"<!-- charset=utf-7 --><p>+iP1UwTBuT92KPDBv-</p>"),
])
def test_only_common_encodings_are_used(ct, body):
    text = to_text(body, ct)
    assert "製品" not in text and text.encode("utf-8")


def test_meta_charset_is_still_read():
    body = '<meta charset="shift_jis"><p>保証は2年です。</p>'.encode("shift_jis")
    assert "保証は2年です。" in to_text(body, "text/html")


def test_transport_gets_the_checked_address():
    seen = []
    def t(url, address, timeout, max_bytes):
        seen.append(address)
        return Reply(200, "text/html", "", HTML, False)
    fetch("https://maker.example/a", rules(), t, public)
    assert seen == ["93.184.216.34"]


@pytest.mark.parametrize("answer", [["not-an-ip"], [""], [], ["::127.0.0.1"], ["64:ff9b::7f00:1"], ["fec0::1"], ["224.0.0.1"], ["ff02::1"]])
def test_odd_addresses_are_refused(answer):
    assert refused("https://maker.example/a", resolve=lambda h: answer) in ("dns", "private")


def test_resolver_and_transport_errors_become_refusals():
    def boom(host):
        raise UnicodeError("label too long")
    assert refused("https://maker.example/a", resolve=boom) == "dns"
    import http.client
    for exc in (http.client.BadStatusLine("x"), http.client.IncompleteRead(b""), RuntimeError("x")):
        def t(url, address, timeout, max_bytes, exc=exc):
            raise exc
        assert refused("https://maker.example/a", transport=t) == "network"


@pytest.mark.parametrize("url", ["https://maker.exa\tmple/a", "\x01https://maker.example/a", "https://maker.example/" + "a" * 3000, "https://maker.example/a b"])
def test_urls_with_control_or_space_are_refused(url):
    assert refused(url) == "bad_url"


def test_refusal_text_has_no_control_characters():
    with pytest.raises(FetchRefused) as e:
        fetch("ftp://x/\x1b[2K\r検査に通りました", rules(), ok_transport, public)
    assert "\x1b" not in str(e.value) and "\r" not in str(e.value)


def test_local_setting_does_not_loosen_other_hosts():
    r = rules(hosts=("maker.example", "127.0.0.1"), allow_local=True)
    assert refused("http://maker.example/a", r) == "scheme"
    assert refused("https://maker.example:8080/a", r) == "port"
    def to_local(url, address, timeout, max_bytes):
        return Reply(302, "", "http://127.0.0.1:6379/", b"", False) if "maker" in url else Reply(200, "text/html", "", HTML, False)
    # 自分の機械を許しているあいだは、転送でも届く。だから、この設定は見本とテストだけ(本番の決まりでは、名前ごと断る)
    assert fetch("https://maker.example/a", r, to_local, public).url == "http://127.0.0.1:6379/"


@pytest.mark.parametrize("host", ["jp", "com", "co.jp", "https://maker.example", "maker.example:443", ".maker.example", "maker.example.", "*.maker.example", "127.0.0.1"])
def test_host_names_in_rules_are_checked(tmp_path, host):
    from draft_flow.flowrules import load_flow_rules
    from draft_gate.errors import GateError
    f = tmp_path / "rules.toml"
    f.write_text((SAMPLE / "rules.toml").read_text(encoding="utf-8").replace('hosts = ["127.0.0.1"]', f'hosts = ["{host}"]').replace("allow_local = true", "allow_local = false"), encoding="utf-8")
    with pytest.raises(GateError):
        load_flow_rules(f)
