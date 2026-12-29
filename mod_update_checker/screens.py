"""In-game RText builders, colour vocabulary and screen formatting helpers.

All builders here take their dependencies (``tr``, ``server``, ``prefix``) explicitly
rather than reading module globals, keeping rendering decoupled from plugin state.
"""

from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from mcdreforged.api.all import (
    CommandSource,
    PluginServerInterface,
    RAction,
    RColor,
    RText,
    RTextBase,
    RTextList,
)

from .config import CONFIRM_TIMEOUT_SECONDS, NOTIFY_MAX_UPDATES
from .report import (
    ALL_STATUSES,
    ELLIPSIS,
    MATCHED_BY_NOTEWORTHY,
    QUARTERS_PER_LETTER,
    ROW_FIELD_BODY,
    ROW_FIELD_MARK,
    ROW_FIELD_NAME,
    ROW_FIELD_NOTE,
    ROW_FIELD_NUMBER,
    STATUS_AWAITING_INSTALL,
    STATUS_ERROR,
    STATUS_NO_COMPATIBLE_BUILD,
    STATUS_OLD_BACKUP,
    STATUS_UP_TO_DATE,
    STATUS_UPDATE_AVAILABLE,
    VERSION_ARROW,
    VERSION_CURRENT,
    VERSION_NEW,
    VERSION_OLD,
    VERSION_PLAIN,
    VERSION_UPSTREAM,
    Report,
    UpdateEntry,
    chat_row_fields,
    display_width,
    entry_line_text,
    format_size,
    has_version_label,
    index_row_fields,
    render_pager,
    text_quarters,
    version_summary,
)

Translator = Callable[..., str]

#: Used for the title bar when the plugin metadata cannot be read.
_FALLBACK_TITLE = "Mod Update Checker"

#: Width the help and status title bars aim to fill.
_TITLE_WIDTH = 53

#: Fewest ``=`` the bar draws on either side, however long the plugin name gets.
_TITLE_BAR_MIN = 3


class Notice(NamedTuple):
    """One line of an in-game message: the text, and what the line is *for*."""

    text: str
    role: str


_NOTICE_COLOURS = {
    "heading": RColor.white,
    "action": RColor.yellow,
    "done": RColor.gray,
    "hint": RColor.gray,
    "update": RColor.blue,
    "blocked": RColor.red,
}

_STATUS_COLOURS = {
    STATUS_UP_TO_DATE: RColor.green,
    STATUS_UPDATE_AVAILABLE: RColor.blue,
    STATUS_AWAITING_INSTALL: RColor.blue,
    STATUS_NO_COMPATIBLE_BUILD: RColor.red,
    STATUS_ERROR: RColor.red,
}

_ROW_FIELD_COLOURS = {
    ROW_FIELD_NUMBER: RColor.yellow,
    ROW_FIELD_NAME: RColor.white,
    ROW_FIELD_BODY: RColor.white,
    ROW_FIELD_NOTE: RColor.yellow,
}

_VERSION_COLOURS = {
    VERSION_OLD: RColor.red,
    VERSION_ARROW: RColor.white,
    VERSION_NEW: RColor.green,
    VERSION_CURRENT: RColor.yellow,
    VERSION_UPSTREAM: RColor.gray,
    VERSION_PLAIN: RColor.white,
}


def _status_colour(status: str) -> Any:
    return _STATUS_COLOURS.get(status, RColor.gray)


def _row_field_colour(entry: UpdateEntry, role: str) -> Any:
    if role == ROW_FIELD_MARK:
        return _status_colour(entry.status)
    if role == ROW_FIELD_BODY and has_version_label(entry):
        return RColor.green
    return _ROW_FIELD_COLOURS[role]


def _field(label: str, value: str, value_colour: Any = RColor.white) -> RTextList:
    """``Label: value`` with the label in aqua."""
    return RTextList(RText(label, RColor.aqua), RText(value, value_colour))


def _reply_lines(source: CommandSource, lines: Any) -> None:
    """One grey line per message — for a screen's closing lines."""
    for line in lines:
        if isinstance(line, RTextBase):
            source.reply(line)
        else:
            source.reply(RText(line, RColor.gray))


def context_field(report: Report, tr: Translator) -> RTextList:
    """``服务端: 26.3 / Fabric（版本来源：server_info）`` — the line under the title bar."""
    server = report.server
    return _field(
        tr("command.status.server_label"),
        tr(
            "command.status.server",
            version=server.mc_version or "?",
            loader=server.loader,
            source=server.mc_version_source,
        ),
        RColor.white,
    )


def version_hover(entry: UpdateEntry, tr: Translator) -> RTextList:
    """``[版本]`` 的浮窗：按 ``_VERSION_COLOURS`` 上色的几段，拼成一个 tooltip。"""
    tooltip = RTextList()
    for kind, text in version_summary(entry, tr):
        tooltip.append(RText(text, _VERSION_COLOURS[kind]))
    return tooltip


def detail_link(command: str, tr: Translator, hover: str = "") -> RText:
    """A ``[详细信息]`` label that runs ``command`` when clicked."""
    link = RText(tr("command.list.detail_link"), RColor.aqua).set_click_event(
        RAction.run_command, command
    )
    if hover:
        link.set_hover_text(hover)
    return link


def status_hover(entry: UpdateEntry, tr: Translator) -> RTextList:
    """The ``[状态: ✔]`` tag's tooltip."""
    tooltip = RTextList(RText(tr("status." + entry.status), _status_colour(entry.status)))
    tooltip.append("\n")
    tooltip.append(RText(tr("explain." + entry.status), RColor.white))
    if entry.matched_by in MATCHED_BY_NOTEWORTHY:
        tooltip.append("\n")
        tooltip.append(RText(tr("matched_by." + entry.matched_by), RColor.gray))
    return tooltip


def facts_hover(entry: UpdateEntry, tr: Translator) -> str:
    """The tooltip behind ``[备份]`` / ``[文件]``."""
    if entry.status == STATUS_OLD_BACKUP:
        return tr("line.old_backup", size=format_size(entry.size_bytes), days=entry.age_days)
    return entry.file_name


def entry_row(
    number: Optional[int],
    entry: UpdateEntry,
    prefix: str,
    tr: Translator,
    verbose: bool = True,
    chat_form: bool = True,
) -> RTextList:
    """One mod as a clickable row: the pieces, coloured, then the button that opens its detail."""
    fields = (
        chat_row_fields(number, entry, tr, verbose=verbose)
        if chat_form
        else index_row_fields(number, entry, tr, verbose=verbose)
    )
    row = RTextList()
    for role, text in fields:
        piece = RText(text, _row_field_colour(entry, role))
        if chat_form:
            if role == ROW_FIELD_NAME:
                piece.set_hover_text(entry.name)
            elif role == ROW_FIELD_BODY:
                piece.set_hover_text(
                    version_hover(entry, tr) if has_version_label(entry) else facts_hover(entry, tr)
                )
            elif role in (ROW_FIELD_NOTE, ROW_FIELD_MARK):
                piece.set_hover_text(status_hover(entry, tr))
        row.append(piece)
    if number is not None:
        row.append(RText("  "))
        row.append(
            detail_link(
                "{} info {}".format(prefix, number),
                tr,
                tr("command.list.detail_hover", command="{} info {}".format(prefix, entry.name)),
            )
        )
    return row


def _list_command(prefix: str, filter_text: str, target: int) -> str:
    """The command that opens page ``target`` of the listing the reader is looking at."""
    parts = [prefix, "list"]
    if filter_text:
        parts.append(filter_text)
    if target > 1:
        parts.append(str(target))
    return " ".join(parts)


def _pager_button(label: str, active: bool, command: str) -> RText:
    """A pager button: aqua and clickable, or dark gray and dead at the end of the range."""
    if active:
        return RText(label, RColor.aqua).set_click_event(RAction.run_command, command)
    return RText(label, RColor.dark_gray)


def pager_row(
    page: int,
    pages: int,
    filter_text: str,
    prefix: str,
    source: CommandSource,
    tr: Translator,
) -> RText:
    """``========  [上一页] 1/2 [下一页]  ========`` — or, for a console, the commands spelled out."""
    def command_for(target: int) -> str:
        return _list_command(prefix, filter_text, target)

    if not getattr(source, "is_player", False):
        return RText(render_pager(page, pages, tr, command_for), RColor.gray)

    caption = "{} {} {}".format(
        tr("command.list.prev"),
        tr("command.list.page_short", page=page, pages=pages),
        tr("command.list.next"),
    )
    bars = max(_TITLE_BAR_MIN, (_TITLE_WIDTH - display_width(caption) - 4) // 2)
    rule = "=" * bars

    row = RTextList(RText(rule, RColor.gold), "  ")
    row.append(_pager_button(tr("command.list.prev"), page > 1, command_for(page - 1)))
    row.append(" ")
    row.append(RText(tr("command.list.page_short", page=page, pages=pages), RColor.yellow))
    row.append(" ")
    row.append(_pager_button(tr("command.list.next"), page < pages, command_for(page + 1)))
    row.append("  ")
    row.append(RText(rule, RColor.gold))
    return row


def _plugin_title(server: Optional[PluginServerInterface]) -> Tuple[str, str]:
    """``(name, version)`` from the plugin metadata, falling back to a constant."""
    getter = getattr(server, "get_self_metadata", None)
    if getter is None:
        return _FALLBACK_TITLE, ""
    try:
        metadata = getter()
    except Exception:  # noqa: BLE001 - a title is not worth failing a command over
        return _FALLBACK_TITLE, ""
    name = str(getattr(metadata, "name", "") or _FALLBACK_TITLE)
    version = str(getattr(metadata, "version", "") or "")
    return name, version


def _title_bar_metrics(
    server: Optional[PluginServerInterface] = None,
) -> Tuple[str, str, int, int]:
    """``(name, version, bars, total)`` — the title bar's arithmetic, in one place."""
    name, version = _plugin_title(server)
    core = "{} v{}".format(name, version) if version else name
    bars = max(_TITLE_BAR_MIN, (_TITLE_WIDTH - len(core) - 4) // 2)
    return name, version, bars, 2 * bars + len(core) + 4


def _title_line(server: Optional[PluginServerInterface] = None) -> RTextList:
    """``========  Mod Update Checker v1.0.0  ========``."""
    name, version, bars, _total = _title_bar_metrics(server)
    rule = "=" * bars
    line = RTextList(RText(rule, RColor.gold), "  ", RText(name, RColor.aqua))
    if version:
        line.append(RText(" v" + version, RColor.yellow))
    line.append("  ")
    line.append(RText(rule, RColor.gold))
    return line


def _fit_rule_caption(caption: str, limit: int) -> str:
    """``caption`` cut to at most ``limit`` columns, ending in an ellipsis."""
    if limit <= 0:
        return ""
    if display_width(caption) <= limit:
        return caption
    ellipsis_w = display_width(ELLIPSIS)
    if ellipsis_w > limit:
        return ""
    kept = ""
    used = 0
    for char in caption:
        char_width = display_width(char)
        if used + char_width + ellipsis_w > limit:
            break
        kept += char
        used += char_width
    return kept + ELLIPSIS


def rule_line(
    caption: str = "", server: Optional[PluginServerInterface] = None
) -> RTextList:
    """``========  caption  ========`` — the plain rule every screen closes with."""
    _name, _version, _bars, total = _title_bar_metrics(server)
    if not caption:
        return RTextList(RText("=" * total, RColor.gold))
    room = total - display_width(caption) - 4
    if room < 2 * _TITLE_BAR_MIN:
        caption = _fit_rule_caption(caption, total - 2 * _TITLE_BAR_MIN - 4)
        room = total - display_width(caption) - 4
    left = max(_TITLE_BAR_MIN, room // 2)
    right = max(_TITLE_BAR_MIN, room - left)
    return RTextList(
        RText("=" * left, RColor.gold), "  ",
        RText(caption, RColor.gray), "  ",
        RText("=" * right, RColor.gold),
    )


def rows_rule_hint(tr: Translator) -> str:
    """The closing rule's caption for screens whose rows carry the two hoverable handles."""
    return tr(
        "command.rule.hint_rows",
        version=tr("line.version_label"),
        status="[{}]".format(tr("line.status_word")),
        details=tr("command.list.detail_link"),
    )


def _help_line(
    description: str,
    command: str,
    action: Any,
    width: int,
    monospaced: bool,
    hover: str = "",
) -> RTextList:
    """One ``!!muc <subcommand>  -- description`` row, left column padded to ``width``."""
    if monospaced:
        padding = " " * max(0, width - len(command))
    else:
        padding = " " * max(
            0, int((width - text_quarters(command)) / QUARTERS_PER_LETTER + 0.5)
        )
    target = command + (" " if action is RAction.suggest_command else "")
    pieces = [
        RText(command, RColor.aqua).set_click_event(action, target),
        RText(padding + " -- ", RColor.gray).set_click_event(RAction.suggest_command, target),
        RText(description, RColor.white).set_click_event(RAction.suggest_command, target),
    ]
    if hover:
        for piece in pieces:
            piece.set_hover_text(hover)
    return RTextList(*pieces)


def list_filter_hover(tr: Translator) -> str:
    """``list`` 那一行的浮窗：能填在后面的状态，一行一个。"""
    options = "\n".join(
        tr("command.help.hover_status_line", name=tr("status." + name), status_key=name)
        for name in ALL_STATUSES
    )
    return tr("command.help.hover_list", options=options)


def confirm_ask(prefix: str, tr: Translator) -> RTextList:
    """The ``type !!muc confirm`` line of every staged plan: the command is a red button."""
    command = "{} confirm".format(prefix)
    sentence = tr("command.action.ask", seconds=CONFIRM_TIMEOUT_SECONDS, command=command)
    before, marker, after = sentence.partition(command)
    if not marker:
        return RTextList(RText(sentence, RColor.gray))
    return RTextList(
        RText(before, RColor.gray),
        RText(command, RColor.red).set_click_event(RAction.suggest_command, command),
        RText(after, RColor.gray),
    )


def backup_line(file_name: str, size_bytes: int, age_days: int, tr: Translator) -> str:
    return tr(
        "command.cleanup.plan_line",
        file=file_name,
        size=format_size(size_bytes),
        days=age_days,
    )


def reason_text(family: str, code: str, tr: Translator) -> str:
    """A short reason code as words, or the text itself when it is not a known code."""
    text = str(code or "")
    key = family + (text or "unknown")
    translated = tr(key)
    return text if translated == key else translated


def install_summary_lines(
    data: Dict[str, Any], tr: Translator, command: str
) -> List[Notice]:
    """The lines that describe one install batch, for the console and for chat."""
    installed = data.get("installed") or []
    lines = [
        Notice(
            tr("install.header", count=len(installed), when=str(data.get("at") or "")),
            "heading",
        )
    ]
    for item in installed[:NOTIFY_MAX_UPDATES]:
        lines.append(
            Notice(
                tr(
                    "install.line",
                    name=item.get("name") or "?",
                    version=item.get("version") or "?",
                    old=item.get("backup_file") or "?",
                ),
                "done",
            )
        )
    if len(installed) > NOTIFY_MAX_UPDATES:
        lines.append(
            Notice(
                tr("report.and_more", count=len(installed) - NOTIFY_MAX_UPDATES, command=command),
                "hint",
            )
        )
    skipped = data.get("skipped") or []
    if skipped:
        lines.append(Notice(tr("install.skipped_header", count=len(skipped)), "blocked"))
        for item in skipped[:NOTIFY_MAX_UPDATES]:
            lines.append(
                Notice(
                    tr(
                        "install.skipped_line",
                        name=item.get("name") or "?",
                        reason=reason_text(
                            "install.reason.",
                            str(item.get("detail") or "unknown"),
                            tr,
                        ),
                    ),
                    "blocked",
                )
            )
    return lines


def notification_lines(report: Report, tr: Translator, command: str) -> List[Notice]:
    """The body of an in-game notification, line by line with its role."""
    lines: List[Notice] = []

    updates = report.updates
    if updates:
        lines.append(Notice(tr("check.in_game_header", count=len(updates)), "heading"))
        for entry in updates[:NOTIFY_MAX_UPDATES]:
            lines.append(Notice(entry_line_text(entry, tr), "update"))
        if len(updates) > NOTIFY_MAX_UPDATES:
            lines.append(
                Notice(
                    tr("report.and_more", command=command, count=len(updates) - NOTIFY_MAX_UPDATES),
                    "hint",
                )
            )
        if report.new_since_last:
            lines.append(
                Notice(
                    tr(
                        "report.new_since_last",
                        count=len(report.new_since_last),
                        names=", ".join(report.new_since_last[:6]),
                    ),
                    "hint",
                )
            )

    pending = report.awaiting_install
    if pending:
        lines.append(Notice(tr("check.in_game_awaiting", count=len(pending)), "heading"))
        for entry in pending[:NOTIFY_MAX_UPDATES]:
            lines.append(Notice(entry_line_text(entry, tr), "update"))
        if len(pending) > NOTIFY_MAX_UPDATES:
            lines.append(
                Notice(
                    tr("report.and_more", command=command, count=len(pending) - NOTIFY_MAX_UPDATES),
                    "hint",
                )
            )
        lines.append(Notice(tr("check.in_game_awaiting_where"), "hint"))

    if not lines:
        lines.append(Notice(tr("report.no_updates"), "hint"))
    elif updates or pending:
        lines.append(Notice(tr("check.in_game_more_hint", command=command), "hint"))
    return lines
