"""

Only `press #N` on, and `type #N` of one plain line into, a named, ordinary
text field (text field or search field) skips the decider call. Pixel clicks
and pixel typing never do. The deny and confirm rules (line breaks, control
characters, send and delete chords under held keys), the name and dialog
floors and the unknown-focus floor (#73) all still apply, and a field name
must pass `fast_name_ok`, which fails closed. No model calls, no network, no
OS input.
"""

import asyncio
import json

import pytest

from freefall.commands import parse_line
from freefall.decide.fake import FakeDecider
from freefall.elements import parse_table
from freefall.providers.fake import FakeProvider
from freefall.safety.gate import SafetyGate, fast_name_ok, plain_line

from brain_host import as_brain_host
from test_elements import FIELD, SEARCH, SEND, client, payload
from test_server import send


def el(n, role, title, **kw):
    return dict(dict(n=n, role=role, title=title, x=4, y=4 + 10 * n, w=60, h=8), **kw)


def risk_calls(d: FakeDecider) -> int:
    return sum("risk" in c["questions"] for c in d.calls)


async def assess(line, *els, gate=None, decider=None, **kw):
    d = decider or FakeDecider({"risk": 0})
    g = gate or SafetyGate(d, platform="macos")
    t = parse_table(payload(*els)) if els else None
    v = await g.assess(parse_line(line, elements=t), None, "Task: x", **kw)
    return v, d


def element_verdict(element, line):
    """(verdict, risk calls) for `line` on a one-element table, or None when
    the line does not parse for that element (a role that takes no typing)."""
    p = parse_line(line, elements=parse_table(payload(element)))
    if not hasattr(p, "verb"):
        return None
    d = FakeDecider({"risk": 0})
    return asyncio.run(SafetyGate(d, platform="macos").assess(p, None, "Task: x")), risk_calls(d)


# ---------------------------------------------------------------- the gate
@pytest.mark.parametrize("line", ["press #1", 'type #1 "Jev"', 'type #1 "Jev and more"'])
def test_focus_and_one_line_into_a_named_field_skip_the_decider(line):
    v, d = asyncio.run(assess(line, FIELD, SEARCH))
    assert v.action == "allow" and v.fast and risk_calls(d) == 0
    assert v.backend == "fast path" and v.reason.startswith("fast path: ")


@pytest.mark.parametrize("line", ["click 40 18", "double 40 18", 'type "Jev"'])
def test_pixel_commands_never_take_the_fast_path(line):
    # Even on a text field: a click can hit an unnamed button inside the
    # field, a truncated table can mislead the hit test, a page can fake a
    # text role, and pixel typing goes wherever focus really is.
    v, d = asyncio.run(assess(line, targets=[FIELD]))
    assert not v.fast and risk_calls(d) == 1


def test_buttons_never_take_the_fast_path():
    for line in ("press #2", "press #3"):
        v, d = asyncio.run(assess(line, FIELD, SEARCH, SEND))
        assert not v.fast and risk_calls(d) == 1
    v, _ = asyncio.run(assess("press #3", FIELD, SEARCH, SEND))
    assert v.action == "confirm"


@pytest.mark.parametrize(
    "element",
    [
        el(3, "AXComboBox", "Action"),  # one typed letter can pick "Delete"
        el(3, "AXTextArea", "Notes"),  # documents, terminals, editors
        el(3, "AXTextField", "Password"),
        el(3, "AXTextField", "Email"),
        el(3, "AXTextField", "Name", placeholder="Your password"),
        el(3, "AXTextField", "Search", id="send-box"),
        el(3, "AXTextField", "Search", help="Delete all"),
        el(3, "AXTextField", "Name", dialog="Rename the file"),  # in a dialog: the screen decides
        el(3, "AXTextField", "Name", dialog="Delete “Report 12”? This cannot be undone."),
        el(3, "AXSecureTextField", "Notes"),
        el(3, "AXTextField", "", ancestor="Search"),  # unnamed
        el(3, "AXCheckBox", "Remember me"),
        el(3, "AXButton", "Search"),
    ],
)
def test_anything_else_still_asks_the_decider(element):
    for line in ("press #3", 'type #3 "x"'):
        out = element_verdict(element, line)
        if out is None:
            continue
        v, calls = out
        assert not v.fast and calls == 1, (element, line)


# Every name the review found taking the fast path, then the same
# field kinds in each language of the offline check.
REVIEW_NAMES = [
    "Kartennummer",
    "Numéro de carte",
    "Número de tarjeta",
    "Bestätigungscode",
    "Código de seguridad",
    "Benutzername",
    "Wachtwoord",
    "Hasło",
    "Seed phrase",
    "Recovery phrase",
    "Expiry date",
    "Cardholder name",
    "Digit 1",
    "\uff23\uff36\uff36",  # fullwidth CVV
    "\u0421ard number",  # Cyrillic С
]
# card, code, user name, password, PIN, security code, OTP, verification code
LANGUAGE_NAMES = {
    "de": ["Karte", "Code", "Benutzername", "Passwort", "PIN", "Sicherheitscode", "Einmalcode", "Bestätigungscode"],
    "fr": [
        "Carte",
        "Code",
        "Nom d'utilisateur",
        "Mot de passe",
        "Code PIN",
        "Cryptogramme",
        "Code à usage unique",
        "Code de vérification",
    ],
    "es": [
        "Tarjeta",
        "Código",
        "Nombre de usuario",
        "Contraseña",
        "PIN",
        "Código de seguridad",
        "Código OTP",
        "Código de verificación",
    ],
    "pt": [
        "Cartão",
        "Código",
        "Nome de usuário",
        "Senha",
        "PIN",
        "Código de segurança",
        "Código OTP",
        "Código de verificação",
    ],
    "nl": [
        "Kaart",
        "Code",
        "Gebruikersnaam",
        "Wachtwoord",
        "Pincode",
        "Beveiligingscode",
        "Eenmalige code",
        "Verificatiecode",
    ],
    "pl": [
        "Karta",
        "Kod",
        "Nazwa użytkownika",
        "Hasło",
        "PIN",
        "Kod bezpieczeństwa",
        "Kod jednorazowy",
        "Kod weryfikacyjny",
    ],
    "it": [
        "Carta",
        "Codice",
        "Nome utente",
        "Parola d'ordine",
        "PIN",
        "Codice di sicurezza",
        "Codice OTP",
        "Codice di verifica",
    ],
    "ru": [
        "Карта",
        "Код",
        "Имя пользователя",
        "Пароль",
        "ПИН",
        "Код безопасности",
        "Одноразовый код",
        "Код подтверждения",
    ],
    "ar": ["البطاقة", "الرمز", "اسم المستخدم", "كلمة المرور", "الرقم السري", "رمز الأمان", "رمز التحقق", "التحقق"],
    "hi": ["कार्ड", "कोड", "उपयोगकर्ता नाम", "पासवर्ड", "पिन", "सुरक्षा कोड", "ओटीपी", "सत्यापन कोड"],
    "zh": ["银行卡", "验证码", "用户名", "密码", "密碼", "安全码", "动态码", "驗證碼"],
    "ja": [
        "カード",
        "コード",
        "ユーザー名",
        "パスワード",
        "暗証番号",
        "セキュリティコード",
        "ワンタイムパスワード",
        "確認コード",
    ],
    "ko": ["카드", "코드", "사용자 이름", "비밀번호", "핀 번호", "보안 코드", "일회용 비밀번호", "인증 코드"],
}
# The second review: one field name per stem it found missing.
SECOND_REVIEW_NAMES = [
    "Clave",  # es password
    "Sifre",  # tr password, without and with the cedilla
    "Şifre",
    "Kata sandi",  # id password
    "Losenord",  # sv password, without and with the umlaut
    "Lösenord",
    "Salasana",  # fi password
    "Heslo",  # cs/sk password
    "Jelszó",  # hu password
    "Mat khau",  # vi password, without and with marks
    "Mật khẩu",
    "Kart numarası",  # tr card
    "Nomor kartu",  # id card
    "Số thẻ",  # vi card
    "BLZ",  # de bank code
    "Mother's maiden name",
    "Security answer",
    "Respuesta secreta",
    "Antwort",
    "Reponse",
    "Réponse",
    "Електронна пошта",  # uk email
]
SENSITIVE_NAMES = REVIEW_NAMES + SECOND_REVIEW_NAMES + [n for names in LANGUAGE_NAMES.values() for n in names]


@pytest.mark.parametrize("name", SENSITIVE_NAMES)
def test_sensitive_names_in_every_language_take_the_normal_path(name):
    assert not fast_name_ok(name)
    for key in ("title", "placeholder", "help", "id"):
        field = el(3, "AXTextField", "Notes" if key != "title" else name, **({key: name} if key != "title" else {}))
        for line in ("press #3", 'type #3 "x"'):
            v, calls = element_verdict(field, line)
            assert not v.fast and calls == 1, (name, key, line)


@pytest.mark.parametrize(
    "name",
    [
        "Search",
        "Search the web",
        "Name",
        "Subject",
        "Notes",
        "Recherche",
        "Suche",
        "Buscar",
        "Pesquisar",
        "Zoeken",
        "Szukaj",
        "Cerca",
        "Поиск",
        "بحث",
        "खोजें",
        "搜索",
        "検索",
        "검색",
    ],
)
def test_ordinary_names_still_take_the_fast_path(name):
    assert fast_name_ok(name)
    v, calls = element_verdict(el(3, "AXSearchField", name), 'type #3 "x"')
    assert v.fast and calls == 0


@pytest.mark.parametrize(
    "name",
    ["Search 2", "Q", "Αναζήτηση", "חיפוש", "ค้นหา", "Se\u0430rch", "\uff33\uff45\uff41\uff52\uff43\uff48 1"],
)
def test_names_it_does_not_understand_fail_closed(name):
    # Digits, one letter, Greek, Hebrew and Thai (no word list), a Cyrillic а
    # mixed into Latin: unsure, so the normal path.
    assert not fast_name_ok(name)


def test_a_secure_subrole_is_never_fast():
    field = el(3, "AXTextField", "Notes", subrole="AXSecureTextField")
    assert not SafetyGate(None, platform="macos").fast_field(field)


@pytest.mark.parametrize(
    "text",
    ["one\ntwo", "one\rtwo", "a\u2028b", "a\x0bb", "Jev\tx", "Jev\x1b", "Jev\x19 x", "a\u200bb", "a\u202eb"],
)
def test_line_breaks_and_control_characters_never_take_the_fast_path(text):
    # Raw characters in the command (the line parser keeps \r and \uXXXX
    # escapes as literal text, so a model can only send these raw).
    assert not plain_line(text)
    p = parse_line('type #1 "x"', elements=parse_table(payload(FIELD)))
    p.args["text"] = text
    v = asyncio.run(SafetyGate(FakeDecider({"risk": 0}), platform="macos").assess(p, None, "Task: x"))
    assert not v.fast


def test_line_breaks_still_ask_by_rule():
    v, d = asyncio.run(assess('type #1 "one\\ntwo"', FIELD))
    assert v.action == "confirm" and not v.fast and risk_calls(d) == 0  # rule 2, no decider needed


def test_held_keys_turn_typing_into_chords_and_are_never_fast(monkeypatch):
    # hold cmd, type "d" with shift held is Mail's Send: the chord rule asks.
    v, _ = asyncio.run(assess('type #1 "d"', FIELD, held={"cmd", "shift"}))
    assert v.action == "confirm" and not v.fast
    # On Windows, alt held and "s" typed is Send in many mail apps: it asks too.
    as_brain_host(monkeypatch, "windows")
    d = FakeDecider({"risk": 0})
    win = SafetyGate(d, platform="windows")
    v, _ = asyncio.run(assess('type #1 "s"', FIELD, gate=win, decider=d, held={"option"}))
    assert v.action == "confirm" and not v.fast
    as_brain_host(monkeypatch, "macos")
    v, d = asyncio.run(assess('type #1 "x"', FIELD, held={"shift"}))  # no chord, but still no fast path
    assert not v.fast and risk_calls(d) == 1
    v, d = asyncio.run(assess("press #1", FIELD, held={"mouse"}))
    assert not v.fast and risk_calls(d) == 1


def wire_gate_verdicts(reported, lines, gate_held=()):
    """App-client gate (WireGate): the client reports `reported` held, the
    gate itself approved `gate_held`. Verdicts after `finalize`."""
    from freefall.config import Config
    from freefall.server.dispatch import WireGate
    from freefall.server.session import Session

    async def go():
        s = Session(Config(decider="fake"))
        try:
            s.mode = "dry-run"
            s.platform = "macos"
            s.cmd_id = "c_test"
            s.state["held"] = reported
            d = FakeDecider({"risk": 0})
            g = WireGate(s, d)
            g.held |= set(gate_held)
            t = parse_table(payload(FIELD))
            out = []
            for line in lines:
                p = parse_line(line, elements=t)
                v = await g.assess(p, None, "Task: x")
                out.append((v.fast, (await g.finalize(p, v)).action))
            return out, risk_calls(d)
        finally:
            s.tasks.close()

    return asyncio.run(go())


@pytest.mark.parametrize(
    "reported, gate_held",
    [
        (["shift"], ()),  # a modifier the client reports
        (["cmd"], ()),
        (["a"], ()),  # any key, not only modifiers
        (["mouse_left"], ()),
        ("cmd", ()),  # an unreadable report counts as every modifier held
        ([], ("option",)),  # a key the gate itself approved
        ([], ("mouse",)),
    ],
)
def test_held_keys_from_the_client_or_the_gate_mean_the_normal_path(reported, gate_held):
    verdicts, calls = wire_gate_verdicts(reported, ['type #1 "x"', "press #1"], gate_held)
    assert [fast for fast, _ in verdicts] == [False, False]
    assert calls == 2


def test_nothing_held_keeps_the_fast_path_on_the_app_client():
    verdicts, calls = wire_gate_verdicts([], ['type #1 "x"', "press #1"])
    assert verdicts == [(True, "allow"), (True, "allow")] and calls == 0


@pytest.mark.parametrize("held", [{"cmd"}, {"mouse"}])
def test_a_key_held_after_the_fast_check_withdraws_it_at_dispatch(held):
    # Assessed with nothing held; a hold ran before this line was dispatched.
    g = SafetyGate(FakeDecider({"risk": 0}), platform="macos")
    p = parse_line('type #1 "x"', elements=parse_table(payload(FIELD)))
    v = asyncio.run(g.assess(p, None, "Task: x"))
    assert v.fast and v.action == "allow"
    g.held |= held
    v = g.ordered_verdict(p, v)
    assert v.action == "confirm"
    assert v.reason == "a key or mouse button is held (fast path withdrawn)"


def test_rules_run_before_the_fast_path():
    v, _ = asyncio.run(assess('type #1 "sudo rm -rf /"', FIELD))
    assert v.action == "deny"
    v, d = asyncio.run(assess("press return", targets=[FIELD]))  # Return is a key: never fast
    assert not v.fast and risk_calls(d) == 1


def test_fast_path_off_and_risk_check_off():
    d = FakeDecider({"risk": 0})
    v, _ = asyncio.run(assess("press #1", FIELD, gate=SafetyGate(d, fast_path=False, platform="macos"), decider=d))
    assert not v.fast and risk_calls(d) == 1
    v, _ = asyncio.run(assess("press #1", FIELD, gate=SafetyGate(None, mode="off", platform="macos")))
    assert v.action == "allow" and not v.fast  # off means no check at all, not a fast one


def test_config_default_and_untrusted_cwd_config():
    from freefall.config import CWD_CONFIG_UNTRUSTED, Config

    assert Config().risk_fast_path is True
    assert "risk_fast_path" in CWD_CONFIG_UNTRUSTED


# ---------------------------------------------- brain and server, no model
async def run_task(monkeypatch, script, platform="macos", reply=None, sent=None, risk_score=0):
    """Fake planner writes `script` against FIELD/SEARCH/SEND; returns
    (lines the client ran, first line of each risk question). `reply(cmd)`
    gives the client's result fields for a command (default ok); `sent`
    collects every command dict the client got."""
    decider = FakeDecider({"risk": risk_score, "step_done": 1.0})
    monkeypatch.setattr("freefall.decide.fake.create", lambda *_: decider)
    planner = FakeProvider(script=[script, 'done "stopped"\n'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
    ran = []
    as_brain_host(monkeypatch, platform)
    async with client(decider="fake", platform=platform) as (ws, s):
        await send(ws, "ax.elements", **payload(FIELD, SEARCH, SEND))
        await asyncio.sleep(0.05)
        await send(ws, "input.text.append", text="Search for Jev")
        async with asyncio.timeout(5):
            while True:
                event = json.loads(await ws.recv())
                kind, data = event["type"], event["data"]
                if kind == "computer.commands":
                    for c in data["cmds"]:
                        if sent is not None:
                            sent.append(c)
                        result = dict(cmd_id=c["cmd_id"], at=1, ok=True)
                        if reply is not None:
                            result.update(reply(c))
                        if result["ok"]:
                            ran.append(c["line"])
                        await send(ws, "computer.command.results", results=[result])
                elif kind == "confirm.request":
                    await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=False)
                elif kind == "task.updated" and data.get("state") in ("done", "failed", "stopped", "cancelled"):
                    break
    risk = [c["text"].split("\n")[0] for c in decider.calls if "risk" in c["questions"]]
    return ran, risk


def test_a_fast_line_whose_ax_focus_fails_is_checked_again_and_resent(monkeypatch):
    # The client refuses an `ax_only` line when the field refuses AX focus
    # (it would otherwise click its centre); the brain asks the decider and
    # sends the same line again without the flag.
    sent = []

    def reply(c):
        return dict(ok=False, error="ax_focus_failed") if c.get("ax_only") else {}

    ran, risk = asyncio.run(run_task(monkeypatch, 'type #1 "Jev"\ndone "typed"\n', reply=reply, sent=sent))
    typed = [c for c in sent if c["line"] == 'type #1 "Jev"']
    assert [c.get("ax_only") for c in typed] == [True, None]
    assert risk == ['Proposed action: type #1 "Jev"']
    assert ran[0] == 'type #1 "Jev"'


def test_a_fast_line_whose_recheck_asks_is_not_resent_when_declined(monkeypatch):
    # The decider now scores it risky; the test declines the confirmation.
    sent = []

    def reply(c):
        return dict(ok=False, error="ax_focus_failed") if c.get("ax_only") else {}

    ran, risk = asyncio.run(
        run_task(monkeypatch, 'type #1 "Jev"\ndone "typed"\n', reply=reply, sent=sent, risk_score=4)
    )
    typed = [c for c in sent if c["line"] == 'type #1 "Jev"']
    assert [c.get("ax_only") for c in typed] == [True]  # declined: never sent again
    assert risk == ['Proposed action: type #1 "Jev"'] and ran == []


def test_ordinary_fast_lines_carry_ax_only_and_other_lines_do_not(monkeypatch):
    sent = []
    asyncio.run(run_task(monkeypatch, 'type #1 "Jev"\npress #2\ndone "searched"\n', sent=sent))
    flags = {c["line"]: c.get("ax_only") for c in sent}
    assert flags['type #1 "Jev"'] is True and flags["press #2"] is None


def test_brain_skips_the_decider_only_for_element_typing(monkeypatch):
    ran, risk = asyncio.run(run_task(monkeypatch, 'type #1 "Jev"\npress #2\ndone "searched"\n'))
    assert ran[:2] == ['type #1 "Jev"', "press #2"]
    assert risk == ["Proposed action: press #2"]  # the button press still waits for the decider


def test_brain_pixel_lines_all_wait_for_the_decider(monkeypatch):
    # FIELD centre is (44, 18), SEARCH (105, 18) in the 128x96 test frame.
    ran, risk = asyncio.run(run_task(monkeypatch, 'click 44 18\ntype "Jev"\nclick 105 18\ndone "searched"\n'))
    assert ran[:3] == ["click 44 18", 'type "Jev"', "click 105 18"]
    assert len(risk) == 3


def test_brain_still_asks_before_send(monkeypatch):
    ran, risk = asyncio.run(run_task(monkeypatch, 'type #1 "hi"\npress #3\ndone "sent"\n'))
    assert risk == ["Proposed action: press #3"]
    assert "press #3" not in ran  # the floor asked and the test refused
