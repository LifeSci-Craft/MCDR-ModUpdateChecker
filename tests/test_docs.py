"""The prose against the code: option names, counts, and which document says what.

Two documents, two readers. ``README.md`` is for whoever installs the plugin: what it does, how
to run it, every option, and how to read a verdict. ``README-dev.md`` is for whoever changes it:
how a verdict is reached, why the version comparison is the way it is, how each claim was
verified, and how to build and release. The split has a rule worth keeping — a user should be
able to read the whole of README.md without meeting an implementation detail, and a developer
should not have to reconstruct the design from the source.

Documentation also rots in a specific way. When the config was grouped into sections, every
option gained a prefix — and the prose kept naming them the old way, in the exact places a
reader goes to *check* the name (``check.ignored_mods`` was still written ``ignored_mods`` in
the troubleshooting section). Nothing failed, because prose has no imports to break.

Same story with the numbers: ``32 项检查`` and ``456 项`` stayed in the README long after both
had moved. A count in prose is a claim, so the ones that can be derived from code are derived
here rather than remembered.

What this file deliberately does *not* do is spell-check the prose. It checks the things that
have a machine-readable source of truth: option paths, counts, links between the two documents,
and the audience split itself.
"""

import json
import re
import unicodedata
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PACKAGE = REPO / "mod_update_checker"

#: The user-facing document, written for whoever installs this.
USER_DOC = "README.md"

#: The developer-facing one. Both are scanned for the invariants below; the checks that are
#: about *what a user is told* name ``USER_DOC`` explicitly.
DEVELOPER_DOC = "README-dev.md"

DOCS = (USER_DOC, DEVELOPER_DOC, "CHANGELOG.md", "tests/README.md")

#: Config sections whose ``section.option`` paths the prose is checked against. ``cleanup`` was
#: missing here, so every ``cleanup.*`` name written in the documents went unchecked — the one
#: hole in the "a dotted path in the prose must be a real option" guard.
SECTIONS = ("server", "check", "report", "sources", "download", "cleanup", "network")

#: A backticked token: ``like.this``. Only simple identifiers, so a path (``lang/zh_cn.json``)
#: or a file with an extension (``report.py``) is never mistaken for an option.
_BACKTICKED = re.compile(r"`([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)*)`")

#: Extensions that turn a dotted token into a file name rather than an option path.
_FILE_SUFFIXES = (".py", ".json", ".md", ".jar", ".txt", ".toml", ".yml", ".yaml", ".log")

#: A block that is *about* wording this project has removed is allowed to quote it. A changelog
#: entry that says "the README used to claim X" has to write X down, and refusing to let it
#: would mean the record of the fix could not be kept.
#:
#: Blank-line separated, not line-by-line: the justification and the quotation it covers are
#: usually on different lines of the same paragraph, and a per-line rule would either miss the
#: quotation or force the marker onto every line.
_SUPERSEDED_CONTEXT = ("旧版", "旧名字", "旧名", "不成立", "过时", "曾经")


def _doc(name: str) -> str:
    return (REPO / name).read_text(encoding="utf-8")


def _asserting_blocks(name: str):
    """``(block, line number)`` for paragraphs that are not explaining a removed claim."""
    text = _doc(name)
    block: list = []
    start = 1
    for number, line in enumerate(text.splitlines() + [""], start=1):
        if line.strip():
            block.append(line)
            continue
        body = "\n".join(block)
        if body and not any(marker in body for marker in _SUPERSEDED_CONTEXT):
            yield body, start
        block = []
        start = number + 1


def _config_paths() -> set:
    from support import option_paths

    import mod_update_checker as plugin

    return option_paths(plugin.Config)


def _legacy_names() -> set:
    import mod_update_checker as plugin

    return set(plugin._LEGACY_FLAT_OPTIONS)


def _message_keys() -> set:
    """Every key in the shipped catalogue.

    Message keys share the section names (``cleanup.notice_confirm``), so a backticked key in the
    prose is shaped exactly like a config path. Without this, naming a message key in the
    changelog fails a guard that is about *options* — and the alternative, writing the key in a
    form the reader cannot grep for, is worse than teaching the guard the difference.
    """
    path = PACKAGE / "lang" / "en_us.json"
    return set(json.loads(path.read_text(encoding="utf-8")))


@pytest.mark.parametrize("name", DOCS)
def test_no_doc_names_a_flat_option_that_the_config_no_longer_has(name):
    """``ignored_mods`` and friends only belong where the rename itself is being explained.

    The failure this prevents is not cosmetic: a reader who copies the name out of the
    troubleshooting section gets a key MCDR silently ignores, and their setting reverts without
    a word — the plugin even warns about exactly this, in the config file, to nobody's benefit
    because the docs had told them the old name.
    """
    legacy = _legacy_names()
    offenders = []
    for block, number in _asserting_blocks(name):
        for line in block.splitlines():
            for token in _BACKTICKED.findall(line):
                if token in legacy:
                    offenders.append((token, "line {}".format(number)))
    assert offenders == [], "{} names removed options:\n{}".format(
        name, "\n".join("  {} — {}".format(*item) for item in offenders)
    )


@pytest.mark.parametrize("name", DOCS)
def test_every_option_path_in_the_docs_exists(name):
    """The other direction: a dotted path written in the prose must be a real option.

    Only tokens whose first segment is one of the config's sections are considered, so
    ``fabric.mod.json`` and ``latest.log`` are not swept in.
    """
    known = _config_paths()
    messages = _message_keys()
    offenders = []
    for block, number in _asserting_blocks(name):
        for line in block.splitlines():
            for token in _BACKTICKED.findall(line):
                if token.endswith(_FILE_SUFFIXES) or "." not in token:
                    continue
                if token in messages:
                    continue
                if token.split(".")[0] not in SECTIONS or token in known:
                    continue
                offenders.append((token, "line {}".format(number)))
    assert offenders == [], "{} names options that do not exist:\n{}".format(
        name, "\n".join("  {} — {}".format(*item) for item in offenders)
    )


def test_the_documented_check_count_is_the_real_one():
    """The developer README quotes how many checks the matrix compares across MCDR versions.

    ``required_keys`` is where that number lives, and it changes whenever a check is added — so
    the sentence is derived from it rather than maintained beside it. (It sat at "32" for two
    releases after the download-mode split made it 36.)
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "mcdr_matrix", REPO / "tools" / "mcdr_matrix.py"
    )
    assert spec is not None and spec.loader is not None
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)

    download_checks = len(tool.required_keys(False))
    assert download_checks > 0
    assert "{} 项检查逐项一致".format(download_checks) in _doc(DEVELOPER_DOC), (
        "{} quotes a different check count than required_keys() reports ({})".format(
            DEVELOPER_DOC, download_checks
        )
    )


#: A Markdown link whose target is a heading in the same file: ``[文字](#锚点)``.
_INTERNAL_LINK = re.compile(r"\]\(#([^)]+)\)")


def _anchor(heading: str) -> str:
    """GitHub's heading-anchor rule: lower-case, drop punctuation, spaces become hyphens.

    Typed out rather than derived from a library because the whole point is to predict what
    *GitHub* does with the heading, and the parts that matter here are the CJK ones: the
    fullwidth colon and comma (``：`` ``，``) are punctuation and disappear, while the
    characters around them are kept. A naive rule that "keeps everything above U+2E80" gets
    the CJK right and the CJK *punctuation* wrong, which is the mistake this function was
    written after making.
    """
    out = []
    for character in heading.strip().lower():
        category = unicodedata.category(character)
        if character in "-_":
            out.append(character)
        elif character.isspace():
            out.append("-")
        elif category.startswith(("P", "S", "C")):
            continue
        else:
            out.append(character)
    return "".join(out)


@pytest.mark.parametrize("name", DOCS)
def test_every_internal_link_lands_on_a_heading_that_exists(name):
    """A ``#anchor`` link outlives the heading it points at by exactly nothing.

    Link rot inside a file is quiet in a different way from a wrong option name: nothing about
    the page looks broken until somebody clicks it, and the edit that breaks it (moving,
    renaming or merging a section) is usually the kind made *for* tidiness. This was written
    after compressing ``README.md`` — a task that is almost entirely "move sections around".
    """
    text = _doc(name)
    available = {
        _anchor(line.lstrip("#").strip())
        for line in text.splitlines()
        if line.startswith("#")
    }
    offenders = sorted({target for target in _INTERNAL_LINK.findall(text)
                        if target not in available})

    assert offenders == [], "{} has links to headings it does not have: {}".format(
        name, offenders
    )


def test_the_docs_do_not_promise_a_read_only_plugin():
    """``mods/`` is writable now, and three separate places used to say it never would be.

    ``install_on_stop`` and ``!!muc install`` both replace jars in ``mods/`` — carefully, and
    only after the server has stopped, but the prose said "从不动 mods/" and "绝不会装进 mods/"
    flatly. A claim like that is worse than no claim: an admin who reads it will not go looking
    for the switch that does exactly what they wanted, and one who finds it anyway will not
    trust the rest of the page.

    The words are asserted to be absent rather than reworded here, because there is no phrasing
    of "it never writes mods/" that is true. A paragraph that is *explaining* the removal may
    still quote the old wording — see ``_SUPERSEDED_CONTEXT`` — but a feature section asserting
    it may not.
    """
    forbidden = ("从不动 `mods/`", "绝不会装进 `mods/`", "它从不改动 `mods/`", "只下载，不安装")
    for name in DOCS:
        for block, number in _asserting_blocks(name):
            for phrase in forbidden:
                assert phrase not in block, "{} (line {}) still claims {!r}".format(
                    name, number, phrase
                )


def test_the_readme_lists_every_command_the_tree_registers():
    """A command nobody documents is a command nobody uses.

    Read off the tree, so adding one without adding it to the README table fails here. The
    help page has the same invariant from the other side (``test_mcdr_entry``), and the two
    together mean a new subcommand has to be discoverable in both places.
    """
    import mod_update_checker as plugin

    registered = set()
    for child in plugin._command_tree("!!muc").get_children():
        registered.update(child.literals)

    readme = _doc(USER_DOC)
    missing = sorted(
        name for name in registered
        if "!!modupdate {}".format(name) not in readme
    )
    assert missing == [], "not documented in {}: {}".format(USER_DOC, missing)


def test_the_user_readme_points_at_the_developer_readme():
    """A document nobody can find is a document nobody reads.

    The split only works if each side names the other: someone who installs the plugin and then
    wonders how a verdict was reached has to be able to get from one to the other without
    guessing a file name. Asserted on the link *target*, not on the label — whether the label
    is code-formatted is not the point.
    """
    assert "]({})".format(DEVELOPER_DOC) in _doc(USER_DOC), (
        "{} never links to {}".format(USER_DOC, DEVELOPER_DOC)
    )
    assert "]({})".format(USER_DOC) in _doc(DEVELOPER_DOC), (
        "{} never links back to {}".format(DEVELOPER_DOC, USER_DOC)
    )


def test_the_user_readme_carries_no_implementation_detail():
    """The audience split, asserted on its most mechanical symptom.

    A user reads ``README.md`` to install the plugin and act on a report. Sections about how
    the comparison algorithm works, how each claim was verified, and how to build the artifact
    belong in the other document — they are the reason the other document exists, and having
    them in both is how the two drift apart again. Their headings are listed here so that
    pasting one back fails.
    """
    forbidden_headings = (
        "它是怎么判断的",
        "版本比对的取舍",
        "这些结论是怎么核验的",
        "开发",
        "发布一个新版本",
    )
    headings = [
        line.lstrip("#").strip()
        for line in _doc(USER_DOC).splitlines()
        if line.startswith("#")
    ]
    intruders = [h for h in headings if any(f in h for f in forbidden_headings)]
    assert intruders == [], "{} has developer sections: {}".format(USER_DOC, intruders)

    developer = _doc(DEVELOPER_DOC)
    for heading in forbidden_headings:
        assert heading in developer, "{} lost the {} section".format(DEVELOPER_DOC, heading)


_REPO_URL = re.compile(r"https://github\.com/([^/\"')\s]+)/([^/\"')\s#]+)")


def test_every_repository_url_names_the_same_repository():
    """The metadata, the user agent and the changelog must agree on one owner/repo.

    Four places name this project's repository, and one of them is what a user clicks when
    something goes wrong. They had drifted apart from reality in a way nothing could catch:
    all four said ``Pau1am/MCDR-ModUpdateChecker`` while the repository actually lives at
    ``LifeSci-Craft/MCDR-ModUpdateChecker``, so the homepage MCDR showed, the "issues" link
    and the identifier sent to Modrinth's API were **all 404**.

    That the owner is the right one is a fact only the live remote knows, so it cannot be
    asserted here; what is asserted is that these four cannot disagree, which is the part that
    rots silently. Changing the owner is then a single edit plus a grep.
    """
    metadata = json.loads((REPO / "mcdreforged.plugin.json").read_text(encoding="utf-8"))
    sources = {
        "plugin.json homepage": metadata["links"]["homepage"],
        "plugin.json source": metadata["links"]["source"],
        "plugin.json issues": metadata["links"]["issues"],
        "checker.py USER_AGENT": (
            PACKAGE / "checker.py"
        ).read_text(encoding="utf-8").split("USER_AGENT = ", 1)[1].split("\n", 1)[0],
        "CHANGELOG.md releases link": next(
            line for line in _doc("CHANGELOG.md").splitlines() if "/releases" in line
        ),
    }
    found = {}
    for label, text in sources.items():
        match = _REPO_URL.search(text)
        assert match is not None, "{} names no github repository: {}".format(label, text)
        found[label] = (match.group(1), match.group(2))

    assert len(set(found.values())) == 1, "the repository urls disagree:\n{}".format(
        "\n".join("  {}: {}/{}".format(label, *value) for label, value in sorted(found.items()))
    )

    # And the author is a person, not a repository: the metadata keeps ``Pau1am`` even though
    # the repo lives under the org. Written in the legacy ``author``/``link`` spelling, which is
    # the only one every MCDR release reads: ``authors``/``links`` arrived in 2.16.0, so on
    # 2.13.0-2.15.7 both the author and the homepage were silently absent from
    # ``!!MCDR plugin list``. ``test_the_metadata_is_readable_on_every_supported_mcdr`` pins the
    # whole shape.
    assert metadata["author"] == ["Pau1am"], metadata["author"]
    assert metadata["link"] == metadata["links"]["homepage"]


def test_the_metadata_is_readable_on_every_supported_mcdr():
    """The declared minimum is 2.13.0, and 2.13.0 understands a *different* set of keys.

    Measured by reading each release's own parser: 2.13.0/2.14.1/2.15.0/2.15.7 have only
    ``author`` (a list of strings) and a top-level ``link``; ``authors``/``links``/``license``
    are 2.16.0 additions. So a plugin declaring 2.13.0 support must use the legacy pair or lose
    its author and homepage on the versions it claims — and must **not** use both, because 2.16.0
    merges them into two authors with the same name.

    This is asserted as a property of the file rather than as a version-by-version matrix: the
    legacy keys are present, the modern ones are only the ones 2.16 reads *in addition* (never
    ``authors``), and no field is one that no release has ever accepted.
    """
    metadata = json.loads((REPO / "mcdreforged.plugin.json").read_text(encoding="utf-8"))

    assert isinstance(metadata.get("author"), list)
    assert all(isinstance(name, str) for name in metadata["author"])
    assert isinstance(metadata.get("link"), str) and metadata["link"].startswith("https://")
    assert "authors" not in metadata, "2.16 would merge this with author into two authors"
    # ``links`` is kept because 2.16 reads it, but only with keys 2.16 actually defines.
    assert set(metadata.get("links", {})) <= {"homepage", "source", "issues"}
    # ``author`` entries are names, not objects: ``{"name": ..., "link": ...}`` inside the legacy
    # list is not a field on any version (2.16's Person has name/email/homepage).
    assert all(isinstance(name, str) for name in metadata["author"])


# --------------------------------------------------------------------------------------
# The version, which is written down in three places by hand
# --------------------------------------------------------------------------------------
#
# `mcdreforged.plugin.json` is what MCDR reads, `CHANGELOG.md`'s top section is what the release
# notes are built from, and the sample status screen in the user README shows a title bar with
# the version in it. All three are edited during a release, none of them imports the others, and
# getting one wrong produces documentation that describes a plugin nobody can install.

#: ``===============  Mod Update Checker v1.5.0  ===============``
_TITLE_BAR_VERSION = re.compile(r"Mod Update Checker v([0-9][\w.\-]*)")

#: The whole line, both sides of ``=`` included — so the sample can be compared to the real one.
_TITLE_BAR_LINE = re.compile(r"^=+  Mod Update Checker v\S+  =+$", re.MULTILINE)


def _shipped_version() -> str:
    return json.loads((REPO / "mcdreforged.plugin.json").read_text(encoding="utf-8"))["version"]


def test_the_readme_sample_shows_the_shipped_version():
    """The sample is a screenshot in text form; a wrong number there is a broken screenshot."""
    found = set(_TITLE_BAR_VERSION.findall(_doc(USER_DOC)))

    assert found == {_shipped_version()}, (
        "the README shows {} but the plugin is {}".format(sorted(found), _shipped_version())
    )


class _SampleMetadata:
    """A plugin metadata object with the shipped version, for the title bar to read."""

    name = "Mod Update Checker"

    def __init__(self, version: str):
        self.version = version


class _SampleServer:
    def get_self_metadata(self):
        return _SampleMetadata(_shipped_version())


def test_the_readme_sample_screens_start_with_the_bar_the_plugin_draws():
    """The samples are screenshots in text form, and the bar around the version is *drawn*.

    ``_title_line`` sizes the ``=`` from ``_TITLE_WIDTH`` and the length of the name and version,
    so a sample with a hand-counted run of ``=`` is a picture of a screen this plugin does not
    produce. Three of them were exactly that: the width constant grew and the samples kept the
    old bar, which nothing noticed because they were only ever checked for the version number.

    Built from the plugin rather than from the constant, so there is no second copy of the
    arithmetic to fall out of step with the first.
    """
    import mod_update_checker as plugin

    expected = str(plugin._title_line(_SampleServer()))
    found = _TITLE_BAR_LINE.findall(_doc(USER_DOC))

    assert found, "the README has no sample screen left"
    assert set(found) == {expected}, "samples show {}, the plugin draws {}".format(
        sorted(set(found)), expected
    )


def test_the_readme_backup_row_is_the_row_the_listing_draws():
    """README 里那句「一行长这样」必须是列表真画出来的那一行。

    与标题栏那条守卫同一个理由：样例是「文本形式的截图」，凭印象写出来的样例会展示一个插件
    并不产生的界面。踩过两次了——先是全角括号和逗号（``retired.jar.old（1.2 MB，已存在 412 天）``），
    后是行改成分列之后（``[备份]`` 中格、各格补白），所以现在比的是**聊天形态的整行**，
    连补白一起——那正是读者在游戏里看到的东西。
    """
    import mod_update_checker as plugin
    from mod_update_checker.cleanup import Backup
    from mod_update_checker.i18n import make_translator
    from mod_update_checker.report import entry_from_backup

    previous = plugin._config
    try:
        # 语言自己钉住：这条比的是 README 里那份中文样例，不靠「上一个测试碰巧设过」。
        config = plugin.Config.get_default()
        config.language = "zh_cn"
        plugin._apply_language(None, config)
        entry = entry_from_backup(Backup("retired.jar.old", 1258291, 412))
        row = plugin._entry_row(2, entry, "!!modupdate")
        drawn = "".join(str(piece) for piece in row.children)
    finally:
        plugin._config = previous
        plugin._apply_language(None, previous)
    assert "retired.jar.old" in drawn  # 前提：这一行画出来是对的
    assert make_translator("zh_cn")("line.backup_label") in drawn

    line = next(
        (
            text.strip().strip("`").split("`")[0]
            for text in _doc(USER_DOC).splitlines()
            if "retired.jar.old" in text and text.startswith("`[")
        ),
        None,
    )
    assert line is not None, "README 里那行备份样例不见了"
    assert line == drawn, "样例是 {!r}，插件画的是 {!r}".format(line, drawn)


def test_the_changelog_leads_with_the_shipped_version():
    """``tools/release.py`` builds the release body from the top ``## `` section.

    So a changelog whose first heading is a version that was never shipped publishes release
    notes for a version that does not exist — and the release itself is still cut from the tag,
    which means nothing else would notice.
    """
    headings = [line for line in _doc("CHANGELOG.md").splitlines() if line.startswith("## ")]

    assert headings, "the changelog has no version sections"
    version = _shipped_version()
    assert re.fullmatch(
        r"## v{}(?: - \d{{4}}-\d{{2}}-\d{{2}})?".format(re.escape(version)),
        headings[0],
    ), headings[0]


def test_the_changelog_keeps_only_the_latest_release():
    """The project's rule, stated at the top of the file and enforced here.

    Older entries live on the Releases page because the file ships inside the plugin, and a
    ``.mcdr`` carrying five versions of history is a file every user downloads and nobody reads.
    """
    headings = [line for line in _doc("CHANGELOG.md").splitlines() if line.startswith("## ")]

    assert len(headings) == 1, headings


def test_every_option_the_config_has_is_written_down_somewhere():
    """The other direction from ``test_every_option_path_in_the_docs_exists``.

    That one catches a name in the prose that the config does not have. This catches the
    opposite and quieter problem: an option that exists, and works, and that nobody can find —
    because the only way to learn about it would be to read the source. The failure looks like
    "the feature is missing", which is how a user reports it.
    """
    from support import option_paths

    import mod_update_checker as plugin

    user_doc = _doc(USER_DOC)
    developer_doc = _doc(DEVELOPER_DOC)
    unexplained = sorted(
        path
        for path in option_paths(plugin.Config)
        if path not in user_doc and path not in developer_doc
    )

    assert unexplained == [], "options nobody documents: {}".format(unexplained)


#: The marker the injection-verification scripts leave in the source while they prove a test can
#: fail. See :func:`test_no_source_file_is_left_in_an_injected_state`.
INJECTION_MARKER = "# injection:"


def test_no_source_file_is_left_in_an_injected_state():
    """注入验证是「把一处守卫改坏、看对应测试是否失败」，所以被中断时源码会**留在坏掉的状态**。

    这不是假想：一次超时把 ``installer.py`` 里刷新备份时间戳的那三行换成了 ``pass``，
    于是「备份的年龄」这条测试开始报 500 天——**看起来像一个真的回归**，而真相是上一轮工具
    没跑完。当时没有人喊一声，是我在下一轮跑全量时才撞见。

    所以这个标记必须被扫出来：留在树里就失败，并指出是哪个文件。修复方式是
    ``tools/mutation_check.py``（它在临时副本里改，从不碰工作树因而不会留下注入状态），
    或者 ``git restore <路径>``。
    """
    offenders = []
    for path in sorted((REPO / "mod_update_checker").rglob("*.py")):
        try:
            if INJECTION_MARKER in path.read_text(encoding="utf-8"):
                offenders.append(str(path.relative_to(REPO)))
        except OSError:
            continue

    assert offenders == [], (
        "these files are still injected, so their guards are disabled: {}".format(offenders)
    )


#: Extensions that are not text and therefore not expected to be LF. ``.mcdr`` is a zip with a
#: different name; the rest are assets.
_BINARY_SUFFIXES = frozenset({".mcdr", ".jar", ".png", ".zip", ".pyc", ".pyo"})

#: Directories that are not part of the source: the object store, the unpacked test
#: dependencies, and the caches. ``.ruff_cache`` holds **binary** entries with no file suffix,
#: and ruff rewrites them as it sees fit — one of them happened to contain the two bytes
#: ``\r\n`` inside a hash, which this test read as a line ending. Cache directories are not
#: source, so they are skipped rather than policed.
_NOT_SOURCE = frozenset({".git", ".testlibs", "__pycache__", ".pytest_cache", ".ruff_cache"})


def test_no_source_file_carries_windows_line_endings():
    """``.gitattributes`` declares ``eol=lf``; the working tree has to agree with it.

    Git normalises on commit, so a CRLF file is invisible in the history — and that is exactly
    why this needs asserting rather than trusting. The damage is elsewhere: a script that reads
    a file and writes it back (the injection helpers in ``bench/`` do precisely that) flips the
    whole file to CRLF on Windows without changing one character of its content, and the next
    diff is a wall of warnings over a file nobody edited. It also cost a round of confusing
    ``git status`` noise once: the files were listed as modified while ``git diff`` printed
    nothing, because only the stat cache had noticed.

    Scanned rather than derived from ``git ls-files --eol``, because the failure this guards
    against happens *before* a commit — at the moment the file is on disk and wrong.
    """
    import os

    offenders = []
    for root, dirnames, filenames in os.walk(REPO):
        dirnames[:] = [name for name in dirnames if name not in _NOT_SOURCE]
        for name in filenames:
            path = Path(root) / name
            if path.suffix.lower() in _BINARY_SUFFIXES:
                continue
            try:
                if b"\r\n" in path.read_bytes():
                    offenders.append(str(path.relative_to(REPO)))
            except OSError:
                continue

    assert offenders == [], "CRLF line endings in: {}".format(offenders)
