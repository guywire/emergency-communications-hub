"""Desk-phone push: what ECH decides to change on a phone, from the phone's own config."""
from ech.core.phone_provision import MAX_LOCAL_CONTACTS, parse_cfg, plan_settings, render_cfg, render_contacts_xml, rsa_encrypt

ECH = {"10.0.0.44", "192.168.1.200"}

EXPORT = """#!version:1.0.0.1
### For security, the following parameters with password haven't been display in this file.
###account.1.password =
account.1.enable = 1
account.1.label = Other PBX
account.1.sip_server.1.address = 10.9.9.9
account.3.enable = 1
account.3.label = ECH101
account.3.sip_server.1.address = 10.0.0.44
account.4.enable = 0
account.4.sip_server.1.address = 192.168.1.200
voice_mail.number.3 = *86
app.hide.icon = Browser/Calendar/Email
"""

OPTS = {"http_port": 8766, "flash_time": 3600, "voicemail_code": "*98", "show_browser": True}


def _books(*filled):
    books = [{"id": str(i), "name": "", "url": ""} for i in range(1, 6)]
    for i, name, url in filled:
        books[i - 1] = {"id": str(i), "name": name, "url": url}
    return books


def test_parse_skips_comments_and_redacted_passwords():
    cfg = parse_cfg(EXPORT)
    assert cfg["account.3.label"] == "ECH101"
    assert not any("password" in k for k in cfg)


def test_plan_targets_only_the_enabled_ech_line():
    want, notes = plan_settings(parse_cfg(EXPORT), _books(), ECH, OPTS)
    assert want["voice_mail.number.3"] == "*98"
    assert "voice_mail.number.1" not in want          # other PBX's line untouched
    assert "voice_mail.number.4" not in want          # disabled line untouched
    assert want["remote_phonebook.data.1.url"] == "http://10.0.0.44:8766/phonebook.xml"
    assert want["remote_phonebook.data.2.url"] == "http://10.0.0.44:8766/phonebook-meshphone.xml"
    assert want["remote_phonebook.data.3.url"] == "http://10.0.0.44:8766/phonebook-streams.xml"
    assert want["remote_phonebook.data.3.name"] == "Audio Streams"
    assert want["features.remote_phonebook.flash_time"] == "3600"
    assert want["app.hide.icon"] == "Calendar/Email"
    assert any("account 3" in n for n in notes)


def test_plan_never_overwrites_someone_elses_phonebook():
    books = _books((1, "Corporate", "https://example.com/dir.xml"),
                   (3, "ECH", "http://10.0.0.44:8766/phonebook.xml"))
    want, _ = plan_settings(parse_cfg(EXPORT), books, ECH, OPTS)
    assert "remote_phonebook.data.1.url" not in want
    assert want["remote_phonebook.data.3.url"].endswith("/phonebook.xml")       # existing ECH slot reused
    assert want["remote_phonebook.data.2.url"].endswith("/phonebook-meshphone.xml")


def test_no_ech_line_means_no_changes():
    cfg = parse_cfg("account.1.enable = 1\naccount.1.sip_server.1.address = 10.9.9.9\n")
    want, notes = plan_settings(cfg, _books(), ECH, OPTS)
    assert want == {} and "no enabled line" in notes[0]


def test_browser_left_alone_when_not_hidden_or_disabled():
    cfg = parse_cfg(EXPORT.replace("app.hide.icon = Browser/Calendar/Email", "app.hide.icon = Email"))
    want, _ = plan_settings(cfg, _books(), ECH, OPTS)
    assert "app.hide.icon" not in want
    want, _ = plan_settings(parse_cfg(EXPORT), _books(), ECH, {**OPTS, "show_browser": False})
    assert "app.hide.icon" not in want


def test_render_cfg_is_importable_format():
    text = render_cfg({"b.key": "2", "a.key": "1"})
    lines = text.splitlines()
    assert lines[0] == "#!version:1.0.0.1"
    assert lines[2:] == ["a.key = 1", "b.key = 2"]


def test_rsa_encrypt_pkcs1_v15_roundtrip():
    # small test key built from known primes
    primes = (1000000007, 998244353, 2147483647, 4294967291)
    n, phi = 1, 1
    for pr in primes:
        n *= pr
        phi *= pr - 1
    e = 65537
    d = pow(e, -1, phi)
    enc = rsa_encrypt("pw", format(n, "x"), format(e, "x"))
    assert enc.startswith("__WUI_ENC__:")
    m = pow(int(enc.split(":", 1)[1], 16), d, n)
    em = m.to_bytes((n.bit_length() + 7) // 8, "big")
    assert em[:2] == b"\x00\x02"
    assert em[em.index(b"\x00", 2) + 1:] == b"pw"


def test_menu_key_takes_first_free_line_key():
    cfg = parse_cfg(EXPORT + "linekey.1.type = 15\nlinekey.2.type = 15\nlinekey.3.type = 81\n")
    want, notes = plan_settings(cfg, _books(), ECH, {**OPTS, "xml_key": "k123"})
    assert want["linekey.4.type"] == "27"
    assert want["linekey.4.value"] == "http://10.0.0.44:8766/yealink/k123/menu.xml"
    assert want["linekey.4.label"] == "ECH"
    assert any("line key 4" in n for n in notes)


def test_menu_key_reuses_its_own_key():
    cfg = parse_cfg(EXPORT + "linekey.1.type = 15\nlinekey.6.type = 27\n"
                    "linekey.6.value = http://10.0.0.44:8766/yealink/old/menu.xml\n")
    want, _ = plan_settings(cfg, _books(), ECH, {**OPTS, "xml_key": "new"})
    assert want["linekey.6.value"].endswith("/yealink/new/menu.xml")
    assert want["linekey.2.value"].endswith("/allstar.xml") and want["linekey.2.label"] == "AllStar"
    assert want["linekey.3.value"].endswith("/m17.xml") and want["linekey.3.label"] == "M17"


def test_panel_keys_keep_their_slots_and_can_be_turned_off():
    cfg = parse_cfg(EXPORT + "\n".join([
        "linekey.1.type = 15",
        "linekey.3.type = 27", "linekey.3.value = http://10.0.0.44:8766/yealink/k/menu.xml",
        "linekey.5.type = 27", "linekey.5.value = http://10.0.0.44:8766/yealink/k/m17.xml",
        "linekey.8.type = 27", "linekey.8.value = http://10.0.0.44:8766/yealink/k/allstar.xml", ""]))
    want, notes = plan_settings(cfg, _books(), ECH, {**OPTS, "xml_key": "k"})
    assert want["linekey.3.label"] == "ECH" and want["linekey.8.label"] == "AllStar" and want["linekey.5.label"] == "M17"
    assert any("AllStar panel on line key 8" in n for n in notes)
    want, _ = plan_settings(cfg, _books(), ECH, {**OPTS, "xml_key": "k", "allstar_key": False, "m17_key": False})
    assert "linekey.8.label" not in want and "linekey.5.label" not in want


def test_no_menu_key_without_xml_key():
    want, _ = plan_settings(parse_cfg(EXPORT), _books(), ECH, OPTS)
    assert not any(k.startswith("linekey.") for k in want)


def test_contacts_xml_groups_dedupes_and_escapes():
    import xml.etree.ElementTree as ET
    xml, n = render_contacts_xml([("ECH", [("KN0O Ext 1", "101"), ("dup", "101"), ("A & B <x>", "201")]),
                                  ("MeshPhone", [("N2MH", "781442010"), ("no number", "")]),
                                  ("Empty", [])])
    assert n == 3
    root = ET.fromstring(f"<r>{xml.split('?>', 1)[1]}</r>")
    assert [g.get("display_name") for g in root.iter("group")] == ["ECH", "MeshPhone"]
    cs = [(c.get("display_name"), c.get("office_number"), c.get("group_id_name")) for c in root.iter("contact")]
    assert cs == [("KN0O Ext 1", "101", "ECH"), ("A & B <x>", "201", "ECH"), ("N2MH", "781442010", "MeshPhone")]


def test_contacts_xml_caps_at_phone_limit():
    _, n = render_contacts_xml([("Big", [(f"p{i}", str(i)) for i in range(MAX_LOCAL_CONTACTS + 50)])])
    assert n == MAX_LOCAL_CONTACTS


# ── Classic Yealink web UI (T4x, e.g. a T46S) ───────────────────────────────

def test_menu_keys_with_a_bad_host_are_rewritten_to_echs_mesh_address():
    # a hand-imported cfg left keys pointing at "102" (an extension, not a host)
    cfg = parse_cfg(EXPORT + "linekey.2.type = 27\nlinekey.2.value = http://102:8766/yealink/K/menu.xml\n"
                             "linekey.4.type = 27\nlinekey.4.value = http://102:8766/yealink/K/m17.xml\n")
    want, _ = plan_settings(cfg, _books(), ECH, {**OPTS, "xml_key": "K", "link_host": "10.0.0.44"})
    assert want["linekey.2.value"] == "http://10.0.0.44:8766/yealink/K/menu.xml"
    assert want["linekey.4.value"] == "http://10.0.0.44:8766/yealink/K/m17.xml"
    assert all(v.startswith("http://10.0.0.44:8766/") for k, v in want.items() if k.endswith(".url"))


def test_mesh_phone_links_use_echs_mesh_address():
    from ech.core.phone_provision import PhoneManager
    m = PhoneManager({"pbx_phones": {"phones": [{"host": "10.5.1.2"}, {"host": "192.168.1.40"},
                                                {"host": "10.5.1.3", "http_host": "ech.local"}]}}, ECH, ".")
    assert [m._link_host(p) for p in m.phones] == ["10.0.0.44", None, "ech.local"]


def test_generic_cfg_server_must_be_an_address():
    from ech.core.phone_provision import valid_server
    assert valid_server("10.13.53.44") and valid_server("ech-pbx.local.mesh")
    assert not valid_server("102") and not valid_server("") and not valid_server("a b")


def test_classic_login_export_and_import(monkeypatch):
    import asyncio
    import base64
    import re
    import httpx
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from ech.core import phone_provision as pp
    # an RSA key the fake phone can decrypt with
    priv = rsa.generate_private_key(public_exponent=65537, key_size=1024).private_numbers()
    N, E, D = priv.public_numbers.n, priv.public_numbers.e, priv.d
    n_hex, e_hex = format(N, "x"), format(E, "x")

    def rsa_dec(h):
        m = pow(int(h, 16), D, N).to_bytes(128, "big")
        return m[m.index(b"\0", 2) + 1:].decode()
    seen = {}

    def handler(req: httpx.Request):
        q = str(req.url)
        if "q=loginForm" in q:
            return httpx.Response(200, headers={"set-cookie": "JSESSIONID=abc123; Path=/"},
                                  text=f'g_rsa_e = "{e_hex}";\ng_rsa_n = "{n_hex}";')
        if "q=login" in q:
            f = dict(x.split("=", 1) for x in req.content.decode().split("&"))
            from urllib.parse import unquote
            k, iv = rsa_dec(unquote(f["rsakey"])), rsa_dec(unquote(f["rsaiv"]))
            dec = Cipher(algorithms.AES(bytes.fromhex(k)), modes.CBC(bytes.fromhex(iv))).decryptor()
            pt = dec.update(base64.b64decode(unquote(f["pwd"]))) + dec.finalize()
            _, sid, pw = pt.rstrip(b"\0").decode().split(";", 2)
            ok = sid == "abc123" and pw == "s3cret"
            return httpx.Response(200, text='<div id="_RES_INFO_">{"authstatus":"%s"}</div>' % ("done" if ok else "error"))
        if "p=status" in q:
            return httpx.Response(200, text='g_phonetype = "T46S";\ng_strFirmware = "66.86.0.15"; 80:5E:C0:00:00:01')
        if "exportcfgconfig" in q:
            return httpx.Response(200, text="#!version:1.0.0.1\naccount.1.enable = 1\n")
        if "type=localcfg" in q:
            seen["maxlength"] = rsa_dec(re.search(r"maxlength=(\w+)", q).group(1))
            seen["body"] = b"linekey.2.type = 27" in req.content
            return httpx.Response(200, text='<div id="_RES_INFO_">{"result":true}</div>')
        return httpx.Response(200, text="")
    real = httpx.AsyncClient

    def client(*a, **k):
        k["transport"] = httpx.MockTransport(handler)
        return real(*a, **k)
    monkeypatch.setattr(pp.httpx, "AsyncClient", client)

    async def run():
        async with pp.YealinkClassicPhone("10.5.1.2", "admin", "s3cret") as ph:
            assert ph.info == {"model": "SIP-T46S", "firmware": "66.86.0.15", "mac": "80:5E:C0:00:00:01"}
            assert "account.1.enable" in await ph.export_cfg()
            await ph.import_cfg("linekey.2.type = 27\n")
        try:
            async with pp.YealinkClassicPhone("10.5.1.2", "admin", "wrong"):
                raise AssertionError("bad password accepted")
        except pp.PhoneError as e:
            assert "refused" in str(e)
        assert await pp.detect_web("10.5.1.2") == "classic"
    asyncio.run(run())
    assert seen == {"maxlength": "abc123;5MB", "body": True}



def test_classic_phonebooks_from_the_remote_phonebook_page():
    from ech.core.phone_provision import parse_classic_phonebooks
    page = ('var g_list = g_json.ParseJSON("{\\"0\\":{\\"name\\":\\"ECH\\",\\"url\\":\\"http:\\/\\/10.0.0.44:8766\\/phonebook.xml\\"},'
            '\\"1\\":{\\"name\\":\\"\\",\\"url\\":\\"\\"}}");\r')
    assert parse_classic_phonebooks(page) == [{"id": "1", "name": "ECH", "url": "http://10.0.0.44:8766/phonebook.xml"},
                                              {"id": "2", "name": "", "url": ""}]
    assert parse_classic_phonebooks("<html>nothing</html>") == []


def _dss_page(items):
    xml = '<?xml version="1.0"?>\n<dsskey>\n' + "".join(
        f'\t<item index="{i}" type="{t}" id="{i}">\n\t\t<itemdata line="{ln}" value="{v}" extension="" label="{lb}" shortlabel="" />\n\t</item>\n'
        for i, (t, ln, lb, v) in enumerate(items)) + "</dsskey>"
    import json as _j
    return "g_dsskeysrcdata = ParseXml(" + _j.dumps(xml) + ");"


def test_classic_keys_never_take_a_default_line_key_of_an_enabled_account():
    from ech.core.phone_provision import parse_classic_linekeys
    # T46S as restored: key 1 = line 1 (not in the cfg export at all), 2 = ECH line (acct 4),
    # 3 = AmateurWire line (acct 2), 4-9 features, 10-16 factory Line keys for accounts 10-16, 17+ N/A
    items = [("15", 0, "AREDN 202", "0"), ("15", 3, "ECH 102", "0"), ("15", 1, "AmateurWire", "0"),
             ("15", 2, "", "0"), ("14", 2, "Intercom", "101"), ("45", 0, "9000", ""), ("61", 0, "", ""),
             ("3", 0, "", ""), ("66", 0, "", "")] + [("15", i, "", "0") for i in range(9, 16)] + [("0", 0, "", "")] * 11
    keys = parse_classic_linekeys(_dss_page(items))
    assert keys["linekey.1.type"] == "15" and keys["linekey.2.line"] == "4" and keys["linekey.27.type"] == "0"
    cfg = {"account.1.enable": "1", "account.2.enable": "1", "account.4.enable": "1", "account.3.enable": "0",
           "account.4.sip_server.1.address": "10.0.0.44", **keys}
    want, notes = plan_settings(cfg, _books(), ECH, {**OPTS, "xml_key": "K"})
    # key 4 is a blank Line key for disabled account 3: free; then the factory keys 10, 11
    assert [k for k in want if k.endswith(".type")] == ["linekey.4.type", "linekey.10.type", "linekey.11.type"]
    assert not any(k.startswith(("linekey.1.", "linekey.2.", "linekey.3.")) for k in want)


def test_intercom_key_dials_echs_intercom_code_on_a_working_line():
    cfg = parse_cfg(EXPORT + "linekey.5.type = 14\nlinekey.5.value = 101\nlinekey.5.line = 2\n"   # account 2: not enabled
                             "linekey.6.type = 14\nlinekey.6.value = *80102\nlinekey.6.line = 3\n"
                             "linekey.7.type = 14\nlinekey.7.value = 5551234\nlinekey.7.line = 1\n")
    want, notes = plan_settings(cfg, _books(), ECH, OPTS)
    assert want["linekey.5.value"] == "*80101" and want["linekey.5.line"] == "3"
    assert want["linekey.6.value"] == "*80102" and "linekey.6.line" not in want      # already right
    assert "linekey.7.value" not in want                                            # not a local extension
    want, _ = plan_settings(cfg, _books(), ECH, {**OPTS, "intercom_code": ""})
    assert "linekey.5.value" not in want


def test_every_connected_phone_gets_an_intercom_key_to_the_others():
    cfg = parse_cfg(EXPORT + "account.3.user_name = 101\nlinekey.1.type = 15\n"
                             "linekey.2.type = 14\nlinekey.2.value = 103\nlinekey.2.line = 3\n")
    want, notes = plan_settings(cfg, _books(), ECH, {**OPTS, "intercom_targets": ["101", "102", "103", "201"]})
    # 101 is this phone, 103 already has a key (repointed), 201 isn't a local extension
    assert want["linekey.2.value"] == "*80103"
    assert {k: v for k, v in want.items() if k.startswith("linekey.3.")} == \
        {"linekey.3.type": "14", "linekey.3.value": "*80102", "linekey.3.line": "3", "linekey.3.label": "Intercom 102"}
    assert not any(v in ("*80101", "*80201") for v in want.values())


def test_wallpaper_for_every_phone():
    want, _ = plan_settings(parse_cfg(EXPORT), _books(), ECH, {**OPTS, "wallpaper": "station.jpg"})
    assert want["phone_setting.backgrounds"] == "Config:station.jpg"
    want, _ = plan_settings(parse_cfg(EXPORT), _books(), ECH, {**OPTS, "wallpaper": "Resource:03.jpg"})
    assert want["phone_setting.backgrounds"] == "Resource:03.jpg"
