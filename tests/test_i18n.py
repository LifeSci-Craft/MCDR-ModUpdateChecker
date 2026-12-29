"""The message catalogues, and whether the code and the catalogues still agree.

A translation file is the one part of a plugin that fails silently. A typo in a key does not
raise — ``translate`` is contractually forbidden from raising — it just prints the raw key in
the middle of an admin's console output. And a key that exists in ``en_us`` but not in
``zh_cn`` degrades to English without anyone noticing.

So the two directions are both checked: nothing the code asks for is missing, and nothing the
catalogue offers has gone stale. The handful of keys built at runtime (``status.<x>``,
``matched_by.<x>`` and ``install.reason.<code>``) cannot be found by scanning, so they are
listed explicitly and checked for completeness instead.
"""

import json
import re
from pathlib import Path

import pytest

from mod_update_checker import i18n
from mod_update_checker.report import ALL_STATUSES
from support import option_paths

REPO = Path(__file__).resolve().parent.parent
PACKAGE = REPO / "mod_update_checker"
CATALOGUES = sorted(PACKAGE.glob("lang/*.json"))

#: Key families whose full name is only known at runtime.
#:
#: ``explain.`` is the ``[状态]`` tag's tooltip — one explanation per status, looked up by the
#: entry's own status string, so the key names never appear literally in the code either.
DYNAMIC_PREFIXES = ("status.", "matched_by.", "install.reason.", "download.reason.", "explain.")

#: Where the reason codes are written down, as named constants. ``_reason_text`` prefixes a
#: record's short code at render time, so the catalogue keys for the two families are invisible
#: to the scanner below; the codes themselves are read out of the two modules that produce
#: them, which keeps the two in step without a second copy of the list.
_REASON_CONSTANT = re.compile(r'^REASON_[A-Z_]+ = "([a-z0-9\-]+)"', re.MULTILINE)
REASON_SOURCES = {
    "install.reason.": PACKAGE / "installer.py",
    "download.reason.": PACKAGE / "downloads.py",
}

#: Values the dynamic families are built from.
#: How an entry was tied to a project. ``fingerprint`` went with CurseForge.
MATCHED_BY_VALUES = ("hash", "name", "manual")

#: A message key used literally in the source, e.g. ``"note.declared_mc"`` or
#: ``"command.help.list"``. Keys are matched by their leading family so that unrelated dotted
#: strings (``"fabric.mod.json"``, ``"example.invalid"``) are not swept in; the dot-suffix is
#: allowed to repeat, since three-segment keys are the norm for subcommands.
#:
#: A new key family has to be added here as well as to the catalogue, or its entries look
#: stale and ``test_no_catalogue_entry_is_stale`` fails — which is the intended behaviour: the
#: list is a deliberate allow-list of the dotted prefixes that mean something to this plugin.
_KEY_IN_CODE = re.compile(
    r'"('
    r'(?:line|note|advisory|report|command|console|check|help|install|language|download'
    r'|detail|cleanup|version)'
    r'\.[a-z_0-9]+(?:\.[a-z_0-9]+)*'
    r')"'
)


def catalogue(language: str) -> dict:
    return json.loads((PACKAGE / "lang" / "{}.json".format(language)).read_text(encoding="utf-8"))


def languages() -> list:
    return [path.stem for path in CATALOGUES]


def config_option_paths() -> set:
    """The config's option paths, which the scanner must not mistake for message keys.

    The two namespaces overlap in spelling: ``check.ignored_mods`` is a config path, and
    ``check.in_game_header`` is a message key, and both start with a segment that looks like a
    key family. Listing the real paths is how the scanner tells them apart — a rule about
    spelling would either miss keys or invent them.
    """
    import mod_update_checker as plugin

    return option_paths(plugin.Config)


def keys_referenced_in_code() -> set:
    found = set()
    for path in PACKAGE.glob("*.py"):
        found.update(_KEY_IN_CODE.findall(path.read_text(encoding="utf-8")))
    # ``_LEGACY_FLAT_OPTIONS`` maps the old flat option names onto their new paths, so the
    # source is full of dotted config strings that were never message keys.
    return found - config_option_paths()


def test_both_catalogues_ship():
    assert languages() == ["en_us", "zh_cn"]


@pytest.mark.parametrize("language", ["en_us", "zh_cn"])
def test_catalogue_is_a_flat_object_of_strings(language):
    data = catalogue(language)
    assert data
    for key, value in data.items():
        assert isinstance(key, str) and key
        assert isinstance(value, str) and value.strip()


def test_catalogues_have_identical_key_sets():
    """A key in one language and not the other means a silent fallback for whoever reads it."""
    english = set(catalogue("en_us"))
    chinese = set(catalogue("zh_cn"))
    assert english - chinese == set(), "missing from zh_cn"
    assert chinese - english == set(), "missing from en_us"


def test_every_key_the_code_asks_for_exists():
    available = set(catalogue("en_us"))
    missing = sorted(keys_referenced_in_code() - available)
    assert missing == []


def test_no_catalogue_entry_is_stale():
    """Catches entries left behind by a rename, which otherwise linger forever."""
    referenced = keys_referenced_in_code()
    dynamic = {
        key
        for key in catalogue("en_us")
        if key.startswith(DYNAMIC_PREFIXES)
    }
    unreferenced = sorted(set(catalogue("en_us")) - referenced - dynamic)
    assert unreferenced == []


def test_the_dynamic_key_families_are_complete():
    available = set(catalogue("en_us"))
    assert {"status." + status for status in ALL_STATUSES} <= available
    assert {"matched_by." + value for value in MATCHED_BY_VALUES} <= available
    # No leftovers in those families either.
    assert {
        key for key in available if key.startswith("status.")
    } == {"status." + status for status in ALL_STATUSES}
    assert {
        key for key in available if key.startswith("matched_by.")
    } == {"matched_by." + value for value in MATCHED_BY_VALUES}
    # 状态标签的浮窗：每个状态一条解释，不多不少——加状态不加解释会在这里失败。
    assert {"explain." + status for status in ALL_STATUSES} <= available
    assert {
        key for key in available if key.startswith("explain.")
    } == {"explain." + status for status in ALL_STATUSES}


def test_every_skip_reason_has_a_translation_and_nothing_else_does():
    """``install.reason.<code>`` and ``download.reason.<code>`` are built at render time.

    Both directions matter: a code with no sentence would print ``install.reason.name-taken``
    into the console or into a player's chat, and a sentence whose code no longer exists is a
    leftover nobody would notice — the failure the two lists above exist to prevent.

    The codes are read from the modules rather than restated here, because a restated list is
    one more thing to update when a new skip reason is added — which is exactly the kind of
    memory test this one replaced.
    """
    available = set(catalogue("en_us"))
    for prefix, source in REASON_SOURCES.items():
        codes = set(_REASON_CONSTANT.findall(source.read_text(encoding="utf-8")))
        assert codes, "no reason codes could be read out of {}".format(source.name)
        assert {prefix + code for code in codes} <= available
        assert {
            key for key in available if key.startswith(prefix)
        } == {prefix + code for code in codes}


def test_every_message_names_the_plugin_from_its_metadata():
    """A message may not open with a ``[badge]`` other than the plugin's own name.

    The Chinese catalogue used to carry two names for the same plugin — ``[Mod Update Checker]``
    on most lines and the translated ``[Mod 更新检查]`` on fifteen others, chosen line by line.
    A player reading two consecutive messages saw the plugin call itself two different things,
    and the name in ``mcdreforged.plugin.json`` was neither of them.
    """
    badge = re.compile(r"^\[([^\]]+)\]\s")
    name = json.loads((REPO / "mcdreforged.plugin.json").read_text(encoding="utf-8"))["name"]
    wrong = []
    for language in languages():
        for key, template in catalogue(language).items():
            match = badge.match(template)
            if match is not None and match.group(1) != name:
                wrong.append((language, key, match.group(1)))
    assert wrong == [], "messages do not use the plugin's own name: {}".format(wrong)


@pytest.mark.parametrize("language", ["en_us", "zh_cn"])
def test_translation_placeholders_are_present_in_both_languages(language):
    """A translation that lost a placeholder prints the whole template unformatted.

    Compared against ``en_us`` rather than against the call sites, because the templates are
    the thing being checked for agreement.
    """
    english = catalogue("en_us")
    other = catalogue(language)
    for key, template in english.items():
        expected = set(re.findall(r"\{(\w+)\}", template))
        actual = set(re.findall(r"\{(\w+)\}", other.get(key, "")))
        assert actual == expected, "placeholder mismatch in {}".format(key)


def test_unknown_placeholder_cannot_break_a_message(monkeypatch):
    """``translate`` must never raise: a bad catalogue must not be able to abort a check."""
    monkeypatch.setitem(i18n._CATALOGS, "xx_test", i18n.Catalog({"k": "{a} and {b}"}, None))
    assert i18n.translate("k", "xx_test", a=1) == "{a} and {b}"
    assert i18n.translate("k", "xx_test", a=1, b=2) == "1 and 2"


def test_missing_key_falls_back_then_shows_itself(monkeypatch):
    assert i18n.translate("no.such.key", "en_us") == "no.such.key"
    # Present in en_us only: a zh_cn reader still gets readable text.
    monkeypatch.setitem(i18n._CATALOGS, "zh_cn2", i18n.Catalog({}, None))
    assert i18n.translate("report.no_updates", "zh_cn2") == i18n.translate(
        "report.no_updates", "en_us"
    )


def test_available_languages_reads_the_package():
    assert i18n.available_languages() == ["en_us", "zh_cn"]


def test_the_language_list_never_falls_below_what_the_package_ships(monkeypatch):
    """The Python 3.8 floor, in the layout where it used to cost a language.

    ``importlib.resources.files`` is 3.9+, and this plugin declares 3.8 as its floor. On 3.8 the
    old call raised ``AttributeError``, the module's ``except Exception`` swallowed it, and the
    ``os.listdir`` fallback then found nothing inside a packed ``.mcdr`` — so
    ``available_languages()`` came back as ``['en_us']`` and a ``zh_cn`` admin was told, in
    English, that their language did not exist. Simulated here by making the enumerator raise and
    the package directory unlistable, which is exactly the 3.8-plus-zip combination.
    """
    def unavailable(_name):
        raise AttributeError("module 'importlib.resources' has no attribute 'files'")

    monkeypatch.setattr(i18n.importlib.resources, "contents", unavailable)
    monkeypatch.setattr(i18n, "_filesystem_dir", lambda: "/nonexistent/inside/a/mcdr/zip")

    assert i18n.available_languages() == sorted(i18n.SHIPPED_LANGUAGES)
    assert "zh_cn" in i18n.available_languages()


def test_a_shrunk_answer_is_widened_to_the_shipped_floor(monkeypatch):
    """A partial listing is no better than none: the floor is what the package is known to hold."""
    monkeypatch.setattr(i18n, "_list_lang_files", lambda: ["en_us.json"])

    assert i18n.available_languages() == ["en_us", "zh_cn"]


def test_a_language_added_to_the_package_is_still_picked_up(monkeypatch):
    """The other direction: the floor must not become a ceiling."""
    monkeypatch.setattr(i18n, "_list_lang_files", lambda: ["en_us.json", "zh_cn.json", "ja_jp.json"])

    assert i18n.available_languages() == ["en_us", "ja_jp", "zh_cn"]


def test_every_shipped_language_actually_has_a_catalogue():
    """The floor is a claim about the package, so it has to be true of the package."""
    for code in i18n.SHIPPED_LANGUAGES:
        assert (PACKAGE / "lang" / "{}.json".format(code)).is_file(), code


@pytest.mark.parametrize(
    "setting,mcdr_language,expected",
    [
        ("auto", "zh_cn", "zh_cn"),
        ("auto", "en_us", "en_us"),
        ("", "zh_cn", "zh_cn"),
        ("zh_cn", "en_us", "zh_cn"),
        ("ZH-CN", "en_us", "zh_cn"),
        ("en_us", "zh_cn", "en_us"),
        # Not shipped: zh_tw is pointed at its readable sibling before English.
        ("zh_tw", "en_us", "zh_cn"),
        # auto defers, so an unsupported MCDR language resolves silently.
        ("auto", "de_de", "en_us"),
    ],
)
def test_language_resolution(setting, mcdr_language, expected):
    choice = i18n.resolve(setting, mcdr_language)
    assert choice.language == expected
    assert choice.note_key is None


def test_an_unknown_configured_language_warns_but_still_works():
    choice = i18n.resolve("klingon", "en_us")
    assert choice.language == "en_us"
    assert choice.note_key == i18n.UNSUPPORTED_KEY
    assert choice.note_args["value"] == "klingon"


def test_make_translator_binds_the_language():
    tr = i18n.make_translator("zh_cn")
    assert tr("report.no_updates") == i18n.translate("report.no_updates", "zh_cn")
    assert "没有发现更新" in tr("report.no_updates")


#: Modules whose literal ``tr("key", **kwargs)`` calls are cross-checked against the catalogue.
#:
#: The three directions a call site can be wrong are all silent: a key that does not exist prints
#: the key, a placeholder the call never passes prints the *whole template* unformatted (that is
#: ``translate``'s contract — never raise), and an argument the template does not use is simply
#: dropped. The last one is what let ``cleanup.notice_confirm`` write ``!!modupdate`` into a
#: message while ``command=`` was being passed and ignored, so it is checked here rather than left
#: to a review.
_TR_CALL_MODULES = ("__init__.py", "config.py", "report.py", "screens.py")


def literal_tr_calls():
    """Every literal ``tr("key", **kwargs)`` call, as ``(module, line, key, keywords)``.

    Only calls whose first argument is a string literal can be checked: a key assembled at
    runtime (``"status." + entry.status``) has no single template to compare against, and those
    families are covered by the completeness tests above.
    """
    import ast

    calls = []
    for name in _TR_CALL_MODULES:
        tree = ast.parse((PACKAGE / name).read_text(encoding="utf-8"), str(PACKAGE / name))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            func_name = getattr(func, "id", None) or getattr(func, "attr", "")
            if func_name not in ("tr", "translate"):
                continue
            if not node.args or not isinstance(node.args[0], ast.Constant):
                continue
            key = node.args[0].value
            if not isinstance(key, str):
                continue
            if any(keyword.arg is None for keyword in node.keywords):
                continue  # ``**something``: what it passes cannot be read off the source
            calls.append((name, node.lineno, key, {kw.arg for kw in node.keywords}))
    return calls


def test_the_literal_calls_can_be_read_off_the_source():
    """A guard for the check below: a scanner that finds nothing would pass silently."""
    calls = literal_tr_calls()

    assert len(calls) > 200, len(calls)
    assert {name for name, _line, _key, _kwargs in calls} == set(_TR_CALL_MODULES)


def test_every_literal_message_is_called_with_exactly_its_placeholders():
    """The call site must pass exactly what the template interpolates — no more, no less.

    Both directions are bugs a reader sees but no test used to catch:

    * a template that wants ``{command}`` while the call passes ``{level}`` prints the raw
      template, ``{command}`` and all, into the admin's chat;
    * a call that passes an argument the template never mentions is the shape F-06 took — the
      argument was there and the sentence had the name hardcoded, so ``!!muc confirm`` produced a
      line telling the reader to type ``!!modupdate confirm``.
    """
    problems = []
    for name, line, key, passed in literal_tr_calls():
        for language in languages():
            template = catalogue(language).get(key)
            if template is None:
                problems.append("{}:{} {} has no {} entry".format(name, line, key, language))
                continue
            needed = set(re.findall(r"\{(\w+)\}", template))
            missing = sorted(needed - passed)
            extra = sorted(passed - needed)
            if missing:
                problems.append(
                    "{}:{} {} [{}] is never passed {}".format(name, line, key, language, missing)
                )
            if extra:
                problems.append(
                    "{}:{} {} [{}] passes unused {}".format(name, line, key, language, extra)
                )
    assert problems == [], "\n".join(problems)


def test_a_translator_says_which_language_it_is():
    """``make_translator`` 把语言挂在它返回的那个可调用对象上。

    ``report.chat_cell_widths`` 拿它当缓存键——那两个格宽是**每行**都要的，而答案只跟语言
    有关。属性要是丢了，缓存不会报错，只会**永远命中同一个槽位**：切了语言之后列宽还是旧语言的
    宽度，屏幕上表现为整列歪掉，而没有任何一条断言在盯着它。所以这条测试钉住属性本身。
    """
    assert i18n.make_translator("zh_cn").language == "zh_cn"
    assert i18n.make_translator("en_us").language == "en_us"
