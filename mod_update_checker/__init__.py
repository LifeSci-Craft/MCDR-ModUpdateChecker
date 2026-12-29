"""Mod Update Checker — an MCDR plugin that tells a server admin which mods are stale.

Fabric has no native notion of "is this mod out of date". The loader reads ``mods/``,
launches, and never asks whether a newer build exists — so the answer has to come from
outside, by comparing each jar against Modrinth, where a mod can be identified by the exact
bytes of its file and so needs no guesswork.

This module is the MCDR-facing shell: configuration, commands, scheduling, notification, and
the translation of a :class:`~mod_update_checker.report.Report` into console lines and
in-game chat. All of the actual work lives in sibling modules that do not import MCDR at all,
which is what makes the logic testable without booting a server.

Nothing here ever modifies ``mods/``. The plugin reports; the admin decides.

Sections, in file order — the banners further down repeat these names, so a reader who wants
one subject can jump straight to it:

1. constants, and the shape of the config file;
2. module state and ``tr``;
3. configuration: loading, repairs, the numeric ranges, the language;
4. running a check: scan, query, notify, report files;
5. installing what was downloaded, and the ledger it reads;
6. in-game screens: title bars, colours, rows, the help page, and the notifications built from
   them — including the join/leave events that decide who gets one;
7. scheduling;
8. commands: permission, the ``.old`` backups and their cleanup, the staged two-step actions
   (download / install / confirm), the status page and ``reload``;
9. the command tree and its completions;
10. MCDR lifecycle: ``on_load`` and the other event handlers.

TODO (split this file up — deliberately not this round): over four thousand lines and 140
top-level definitions in one module is more context than any one change should have to read, and
the boundaries are already visible in the section list above. The plan worked out in the entry
layer's review (§4 of the audit report) is, in dependency order:

* ``state.py`` — the module globals plus ``tr``, so no other module needs ``global`` (now
  spread over nine functions here);
* ``config.py`` — the config classes, the legacy flat-name map, ``_load_config`` and friends;
* ``screens.py`` — every ``RText`` builder and the colour vocabulary, taking ``server`` /
  ``config`` as parameters rather than reading the globals (``_show_help`` and the title-bar
  helpers still read both; ``_status_screen`` already takes everything it needs);
* ``actions.py`` — the staged two-step state machine (``_take_pending`` and the staging
  helpers), which is the part that most deserves tests of its own;
* ``lifecycle.py`` — the three scheduler functions and the four MCDR event handlers, which
  **must** stay module-level functions with their event names re-exported here, because MCDR
  discovers them by name (see the lifecycle banner);
* ``commands.py`` — the command tree and one entry point per subcommand.

Four things have to be handled together with the move, or the split makes things worse: the
``global`` statements have to become attribute writes on ``state``; ``screens.py`` must be
callable without a running MCDR; ``report.py``'s public surface should shrink at the same
time (its ``__all__`` lists far more than the entry layer imports); and each module moved has
to be re-exported from here, because the tests patch these names on the package.
"""

import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import (
    Any,
    Dict,
    Iterable,
    List,
    Optional,
    Sequence,
    Set,
    Tuple,
)

from mcdreforged.api.all import (
    CommandSource,
    GreedyText,
    Literal,
    PluginServerInterface,
    RAction,
    RColor,
    RText,
    RTextBase,
    RTextList,
)

from . import i18n
from .checker import CheckOptions, Checker
from .cleanup import Backup, expired, list_backups, remove_backups, total_bytes
from .config import (
    ALL_TARGET,
    AMBIGUOUS_NAMES,
    BULK_PLAN_ROWS,
    CACHE_FILE_NAME,
    CLEANUP_PLAN_ROWS,
    CONFIG_FILE_NAME,
    CONFIRM_TIMEOUT_SECONDS,
    DOWNLOAD_LEDGER_FILE_NAME,
    DOWNLOAD_LOG_LIMIT,
    INSTALL_REPORT_FILE_NAME,
    NOTIFY_MAX_UPDATES,
    REPORT_FILE_NAME,
    REPORT_TEXT_FILE_NAME,
    ROOT_LITERALS,
    CacheConfig,
    CheckConfig,
    CleanupConfig,
    Config,
    DownloadConfig,
    ModrinthConfig,
    NetworkConfig,
    ReportConfig,
    ServerConfig,
    SourcesConfig,
    _LEGACY_FLAT_OPTIONS,
    _NUMERIC_RANGES,
    _Grouped,
    _check_options,
    _config_path,
    _download_rate_limiter,
    _file_leaf_paths,
    _first_bad_option,
    _leaf_paths,
    _load_previous_report,
    _make_http_client,
    _precheck_config,
    _report_still_applies,
    _working_directory,
    clamp_and_report as _config_clamp_and_report,
    load_config as _config_load_config,
    manual_map_path as _config_manual_map_path,
    report_config_file_state as _config_report_file_state,
    resolve_download_folder,
    warn_about_flat_legacy_options as _config_warn_legacy,
)
from .downloads import (
    STATUS_ALREADY_PRESENT,
    STATUS_DOWNLOADED,
    STATUS_FAILED,
    STATUS_SKIPPED,
    DownloadLedger,
    DownloadOptions,
    DownloadOutcome,
    Downloader,
    classify_downloaded,
    entry_key,
    safe_jar_name,
)
from .installer import (
    STATUS_INSTALLED as INSTALL_INSTALLED,
    InstallOptions,
    install_pending,
    pending_records,
)
from .jsonfile import read_json, write_json, write_text
from .projectmap import ProjectMap, resolve_map_file
from .report import (
    ALL_STATUSES,
    CHAT_PAGE_LINES,
    ROW_FIELD_BODY,
    ROW_FIELD_MARK,
    ROW_FIELD_NAME,
    ROW_FIELD_NOTE,
    ROW_FIELD_NUMBER,
    STATUS_AWAITING_INSTALL,
    STATUS_ERROR,
    STATUS_LOCAL_AHEAD,
    STATUS_NO_COMPATIBLE_BUILD,
    STATUS_OLD_BACKUP,
    STATUS_UP_TO_DATE,
    STATUS_UPDATE_AVAILABLE,
    Report,
    SummarySection,
    UpdateEntry,
    action_row,
    entry_detail_rows,
    entry_line_text,
    format_size as _format_size,
    render_full,
    render_index,
    render_summary,
    reset_cell_width_cache,
    summarise,
    text_quarters,
)
from .scanner import (
    ScanResult,
    directory_error as _scanner_directory_error,
    iter_mod_jars as _scanner_iter_mod_jars,
    list_mod_jars,
    resolve_mods_directory,
    scan_mods,
)
from .screens import (
    _FALLBACK_TITLE,
    _NOTICE_COLOURS,
    _ROW_FIELD_COLOURS,
    _STATUS_COLOURS,
    _TITLE_BAR_MIN,
    _TITLE_WIDTH,
    _VERSION_COLOURS,
    Notice,
    _field,
    _fit_rule_caption,
    _help_line,
    _list_command,
    _pager_button,
    _plugin_title,
    _reply_lines,
    _row_field_colour,
    _status_colour,
    _title_bar_metrics,
    _title_line,
    backup_line as _screens_backup_line,
    confirm_ask as _screens_confirm_ask,
    context_field as _screens_context_field,
    detail_link as _screens_detail_link,
    entry_row as _screens_entry_row,
    facts_hover as _screens_facts_hover,
    install_summary_lines as _screens_install_summary_lines,
    list_filter_hover as _screens_list_filter_hover,
    notification_lines as _screens_notification_lines,
    pager_row as _screens_pager_row,
    reason_text as _screens_reason_text,
    rows_rule_hint as _screens_rows_rule_hint,
    rule_line as _screens_rule_line,
    status_hover as _screens_status_hover,
    version_hover as _screens_version_hover,
)
from .serverinfo import detect as detect_server_context
from .upstream import HttpClient

directory_error = _scanner_directory_error
iter_mod_jars = _scanner_iter_mod_jars

# Re-exported symbols from sibling entry modules (used by tests & callers).
_REEXPORTS = (
    CheckOptions,
    RTextBase,
    CacheConfig,
    CheckConfig,
    CleanupConfig,
    DownloadConfig,
    ModrinthConfig,
    NetworkConfig,
    ReportConfig,
    ServerConfig,
    SourcesConfig,
    _Grouped,
    _LEGACY_FLAT_OPTIONS,
    _NUMERIC_RANGES,
    _FALLBACK_TITLE,
    _TITLE_BAR_MIN,
    _TITLE_WIDTH,
    _ROW_FIELD_COLOURS,
    _STATUS_COLOURS,
    _VERSION_COLOURS,
    _file_leaf_paths,
    _first_bad_option,
    _leaf_paths,
    _precheck_config,
    _download_rate_limiter,
    _list_command,
    _pager_button,
    _plugin_title,
    _row_field_colour,
    _title_bar_metrics,
    _fit_rule_caption,
    BULK_PLAN_ROWS,
    CLEANUP_PLAN_ROWS,
    CONFIRM_TIMEOUT_SECONDS,
    NOTIFY_MAX_UPDATES,
    STATUS_LOCAL_AHEAD,
    STATUS_UP_TO_DATE,
    STATUS_ERROR,
    STATUS_NO_COMPATIBLE_BUILD,
    ROW_FIELD_BODY,
    ROW_FIELD_MARK,
    ROW_FIELD_NAME,
    ROW_FIELD_NOTE,
    ROW_FIELD_NUMBER,
)

# --------------------------------------------------------------------------------------
# Deletion kinds
# --------------------------------------------------------------------------------------

_KIND_DELETE = "delete"
_KIND_DELETE_EXPIRED = "delete_expired"
_KIND_DELETE_ALL = "delete_all"
_BULK_DELETE_KINDS = (_KIND_DELETE_EXPIRED, _KIND_DELETE_ALL)
_DELETE_KINDS = (_KIND_DELETE,) + _BULK_DELETE_KINDS


# --------------------------------------------------------------------------------------
# Module state and ``tr``
#
# MCDR reloads a plugin by constructing a fresh module, so anything that should survive
# ``!!MCDR reload plugin`` is deliberately kept in module globals and carried over in
# ``on_load`` — most importantly the last report, which an admin will be looking at.
#
# The other globals fall into three groups, and it helps to know which is which when reading
# the functions below: the *inputs* (``_config``, ``_server``, ``_translator``), the *results*
# (``_last_report``), and the *locks and events* that keep the threads apart (``_check_lock``,
# ``_stop_event``, ``_pending_lock``, ``_inflight_lock``, ``_status_lock``).
# --------------------------------------------------------------------------------------

_config: Config = Config.get_default()
_translator = None
_server: Optional[PluginServerInterface] = None
_last_report: Optional[Report] = None
_online_players: Set[str] = set()
_online_players_lock = threading.Lock()
_check_lock = threading.Lock()
_stop_event = threading.Event()
_scheduler_thread: Optional[threading.Thread] = None

#: The ``!!muc download`` / ``!!muc install`` waiting for a ``!!muc confirm``.
#:
#: Kept in module state rather than per-source, because ``confirm`` is typed as its own command
#: and has nothing to correlate with. Guarded by its own lock: commands run on MCDR's task
#: executor, and the two-step form means two of them arrive at unrelated moments.
#:
#: Read and emptied in the same critical section — see :func:`_take_pending`. Splitting those two
#: steps is how one plan gets carried out twice.
_pending_action: Optional[Dict[str, Any]] = None
_pending_lock = threading.Lock()

#: Download file names whose transfer is running right now, and the lock that owns them.
#:
#: A second ``!!muc download`` for the same build — two admins, or one admin pressing enter
#: twice — would otherwise open a second connection for the same bytes and race its own ledger
#: record. The name is the key because the name is what ends up on disk.
_inflight_downloads: Set[str] = set()
_inflight_lock = threading.Lock()

#: True while one ``!!muc status`` is being assembled. The command now scans ``mods/`` on its own
#: thread, so without this two quick invocations would both read the whole folder for one screen.
_status_lock = threading.Lock()

#: What ``is_server_running`` last said, and the answer used when that probe fails (see
#: :func:`_server_running`). Starts optimistic on purpose.
_last_server_running = True


def tr(key: str, **kwargs: Any) -> str:
    """Translate in the plugin's configured language."""
    if _translator is None:
        return i18n.translate(key, **kwargs)
    return _translator(key, **kwargs)


# --------------------------------------------------------------------------------------
# Configuration wrappers (schema and helpers live in ``config.py``)
# --------------------------------------------------------------------------------------


def _warn_about_flat_legacy_options(
    server: PluginServerInterface, raw: Dict[str, Any]
) -> bool:
    return _config_warn_legacy(server, raw, tr)


def _report_config_file_state(
    server: PluginServerInterface,
    config: Config,
    path: str,
    existed_before: bool,
    leaves_before: Optional[List[str]],
    legacy_rebuilt: bool,
) -> None:
    _config_report_file_state(
        server, config, path, existed_before, leaves_before, legacy_rebuilt, tr
    )


def _load_config(server: PluginServerInterface) -> Config:
    return _config_load_config(server, _apply_language, tr)


def _clamp_and_report(server: PluginServerInterface, config: Config) -> List[str]:
    return _config_clamp_and_report(server, config, tr)


def _apply_language(server: PluginServerInterface, config: Config) -> None:
    """Pick a language and warn once if the configured one is not shipped."""
    mcdr_language = None
    getter = getattr(server, "get_mcdr_language", None)
    if callable(getter):
        try:
            mcdr_language = getter()
        except Exception as error:  # noqa: BLE001 - an older MCDR simply has no such API
            mcdr_language = None
            server.logger.debug("get_mcdr_language() failed: {}".format(error))

    choice = i18n.resolve(config.language, mcdr_language)
    global _translator
    _translator = i18n.make_translator(choice.language)
    if choice.note_key:
        server.logger.warning(tr(choice.note_key, **choice.note_args))


def _scan_current(
    server: PluginServerInterface, config: Config, hashes: bool = True
) -> Tuple[ScanResult, Any]:
    """Scan the mods folder and resolve the server context. Reads only."""
    working_directory = _working_directory(server)
    directory = resolve_mods_directory(working_directory, config.server.mods_directory)
    scan = scan_mods(directory, logger=server.logger, hashes=hashes)

    information_version = None
    try:
        information_version = server.get_server_information().version
    except Exception as error:  # noqa: BLE001 - offline servers have nothing to report
        information_version = None
        server.logger.debug(
            "server information unavailable, falling back to the log and mod metadata: "
            "{}: {}".format(type(error).__name__, error)
        )

    context = detect_server_context(
        working_directory=working_directory,
        configured_version=config.server.mc_version,
        configured_loader=config.server.loader,
        server_information_version=information_version,
        scan=scan,
    )
    return scan, context


# --------------------------------------------------------------------------------------
# Running a check
# --------------------------------------------------------------------------------------


def _run_check(
    server: PluginServerInterface,
    source: Optional[CommandSource] = None,
    announce_clean: bool = True,
    broadcast: bool = True,
) -> Optional[Report]:
    """Scan, query and report. Safe to call from any thread; only one runs at a time.

    Gives up when the server is stopping, and gives up **twice**: once before the scan and once
    after the queries, before the result is stored. A check that runs to completion after a stop
    describes a server that no longer exists, and the report it writes is read back at the next
    startup and reused (``_report_still_applies`` cannot tell the difference — nothing about the
    mods folder changed), so an admin would be told about the state of the server as it was
    stopping. The first checkpoint also stops a check that a stop raced into starting at all;
    the second is the one that matters, because the scan and the network calls take seconds and
    a stop can arrive in the middle of them.
    """
    global _last_report
    if not _check_lock.acquire(blocking=False):
        if source is not None:
            source.reply(tr("command.check_already_running"))
        return None

    try:
        if _stop_event.is_set():
            return None
        config = _config
        # Captured before this run replaces it: the difference between the two is the only
        # thing that can tell "this update is new" from "this update is still waiting".
        previous = _last_report
        scan, context = _scan_current(server, config)
        if not os.path.isdir(scan.directory):
            message = tr("console.no_mods_directory", directory=scan.directory)
            if source is not None:
                source.reply(message)
            else:
                server.logger.warning(message)
            return None
        if getattr(scan, "directory_error", ""):
            # The folder is there but cannot be listed, so every mod would look absent and the
            # report would say "nothing to update" about a folder nobody has read. Refusing the
            # run is the only answer that cannot be mistaken for a clean result.
            message = tr(
                "command.check.mods_unreadable",
                directory=scan.directory,
                error=scan.directory_error,
            )
            server.logger.warning(message)
            if source is not None:
                source.reply(message)
            return None

        checker = Checker(
            _check_options(config, context.mc_version, context.loader), logger=server.logger
        )
        # ``Path`` rather than the ``os.path.join`` result: the cache is a filesystem object
        # and every method on it uses the pathlib API. Passing a bare string here is what
        # made the shipped default config crash on the first check, so the type is made
        # explicit at the boundary rather than left to whatever the join returned.
        cache_path = (
            Path(server.get_data_folder()) / CACHE_FILE_NAME
            if config.network.cache.enabled
            else None
        )
        report = checker.run(
            scan, context, cache_path=cache_path, map_path=_manual_map_path(server, config)
        )
        if _stop_event.is_set():
            # The server stopped while the queries were in flight. Drop the whole run: storing
            # it would both replace a good report with a stale one and have the download
            # reconciliation act on a server that is no longer running.
            return None
        _last_report = report

        # Before the notification, not after it. What the admin reads has to describe the state
        # they are in when they read it: a build that gets fetched a moment later would
        # otherwise be announced as "not yet downloaded" and then downloaded, which makes the
        # report wrong the instant it is printed. The cost is waiting for the transfers, so a
        # line saying how many are starting goes out first.
        fetched, fetched_bytes = _reconcile_downloads(server, report, config)

        # Its own line, right after the transfers it is about, and before the summary: an admin
        # who stepped away while the files were coming down needs exactly one sentence saying
        # they arrived and what to do next, and it reads in the wrong order if it ends up below
        # a state description it is not part of.
        if fetched:
            _announce_download_complete(server, fetched, fetched_bytes, broadcast=broadcast)

        # After the download reconciliation, so the comparison describes the report as it will
        # be read: a build that was fetched just now is no longer "an update available".
        report.record_new_since(previous)

        _notify(server, report, source=source, announce_clean=announce_clean,
                broadcast=broadcast)

        # 在 Mod 汇总之后：这是家务，不是这次检查的结论。它自己带开关（cleanup.enabled），
        # 不看 report.updates_only —— 那项管的是「没问题就别啰嗦」，而备份是另一回事。
        _announce_cleanup(server, broadcast=broadcast)

        if config.report.write_file:
            _write_report_files(server, report)
        return report
    except Exception as error:  # noqa: BLE001 - a check must never take the server down
        server.logger.exception("mod update check failed")
        message = tr("check.finished_failed", error="{}: {}".format(type(error).__name__, error))
        if source is not None:
            source.reply(message)
        else:
            server.logger.error(message)
        return None
    finally:
        _check_lock.release()


def _manual_map_path(
    server: PluginServerInterface, config: Config
) -> Optional[Path]:
    return _config_manual_map_path(server, config, tr)


def _write_report_files(server: PluginServerInterface, report: Report,
                        announce: bool = True) -> None:
    """Persist the report as JSON (for scripts) and as text (for a human).

    ``announce=False`` for the write that follows a deletion: the "报告已写入" line belongs to
    "a check just finished", and printing it after a command makes it read as though something
    was checking behind the admin's back.

    Both files go through :mod:`mod_update_checker.jsonfile`'s writers, and were the last two
    writers in the plugin opening a file by hand. That matters most for the JSON one, which is
    read back at startup: a process killed mid-write used to leave a truncated
    ``last_report.json``, ``Report.from_json`` then answers ``None`` for it, and the admin's
    report silently became "no check has run yet" — the exact failure the atomic-write helper
    exists to prevent, on the one file it was not applied to. The text rendering is written the
    same way, so the two cannot disagree about which of them is safe.
    """
    folder = server.get_data_folder()
    targets = (
        (REPORT_FILE_NAME, "json", report.to_dict()),
        (REPORT_TEXT_FILE_NAME, "text", "\n".join(render_full(report, tr)) + "\n"),
    )
    for name, kind, content in targets:
        path = os.path.join(folder, name)
        try:
            if kind == "json":
                write_json(path, content)
            else:
                write_text(path, content)
        except OSError as error:
            server.logger.warning("could not write {}: {}".format(path, error))
    if announce:
        server.logger.info(
            tr("console.report_saved", path=os.path.join(folder, REPORT_FILE_NAME))
        )


def _notify(
    server: PluginServerInterface,
    report: Report,
    source: Optional[CommandSource] = None,
    announce_clean: bool = True,
    broadcast: bool = True,
) -> None:
    """Print the result to the console, to the invoker, and optionally into the game."""
    lines = render_summary(report, tr, command=_reply_command)

    # The console is the primary channel: an automatic check the admin did not trigger still
    # has to be visible in the log. When the check is configured to speak up only about
    # problems, a clean run is reduced to a single line — silence would be indistinguishable
    # from a check that never ran.
    if report.actionable_count or announce_clean:
        # Plain strings, not RText: MCDR's log formatter runs the message through ``str()``
        # and ``RTextBase.__str__`` returns plain text, so colour logged here would be
        # silently discarded. So is every click: the log line is text. The screens in
        # ``_reply_summary`` are where the colour and the buttons are, because that is the
        # path that actually renders them.
        for line in lines:
            server.logger.info(line)
    else:
        server.logger.info(tr("check.finished_clean"))

    if source is not None:
        _reply_summary(source, report, prefix=_reply_command)

    if broadcast and _config.report.in_game and report.has_updates:
        _notify_in_game(server, report)


def _sync_download_state(
    server: PluginServerInterface, report: Report, config: Config
) -> Tuple[Optional[Path], Optional[DownloadLedger]]:
    """Load the ledger, prune it, and move already-fetched builds out of the update list.

    Runs whether or not downloading is currently enabled. The download folder says what has
    been fetched, and that stays true after the option is switched off — an admin who turns it
    off should still be told that the file is sitting there waiting, rather than being told
    again that an update exists.
    """
    folder, reason = resolve_download_folder(server, config)
    if folder is None:
        if config.download.enabled:
            server.logger.warning(
                tr("download.bad_folder", name=config.download.folder_name, reason=reason)
            )
        return None, None

    # Recorded on the report so the summary can name the folder: "ready to be installed"
    # without saying where is only half an answer.
    if config.download.enabled or folder.is_dir():
        report.download_folder = str(folder)

    ledger = DownloadLedger(Path(server.get_data_folder()) / DOWNLOAD_LEDGER_FILE_NAME,
                            logger=server.logger)
    if folder.is_dir() and ledger.prune(folder):
        # Records for files that are no longer there: the admin installed them, or removed
        # them. Either way the bookkeeping should follow.
        ledger.save()
    classify_downloaded(report.entries, folder, ledger)
    return folder, ledger


def _reconcile_downloads(
    server: PluginServerInterface, report: Report, config: Config
) -> Tuple[int, int]:
    """Bring the download folder and the report into agreement, fetching what is missing.

    Wholly self-contained. The check has already succeeded by the time this runs, so nothing in
    here — a misconfigured folder, an unreachable host, a full disk, a bug in the summary
    formatting — may turn a successful check into a reported failure.

    Returns ``(count, bytes)`` for the files that were **newly** fetched, which is what the
    completion notice is about: a file that was already sitting in the folder is not news, and
    announcing it again on every run is how the notice would become noise.
    """
    http: Optional[HttpClient] = None
    fetched_count = 0
    fetched_bytes = 0
    try:
        folder, ledger = _sync_download_state(server, report, config)
        if folder is None or not config.download.enabled:
            return 0, 0

        waiting = report.updates
        if waiting:
            server.logger.info(tr("download.starting", count=len(waiting)))

        options = DownloadOptions(
            folder=folder,
            max_bytes=max(1, int(config.download.max_size_mb)) * 1024 * 1024,
            retries=max(0, int(config.download.retries)),
        )
        http = _make_http_client(config)
        outcomes = Downloader(http, options, logger=server.logger, ledger=ledger).run(
            report.entries
        )
        # Anything that just arrived or was verified present is already hashed — flip directly
        # to awaiting_install without re-reading and re-hashing the jars from disk.
        _mark_ready_from_outcomes(report.entries, outcomes)
        _log_download_outcomes(server, report, outcomes, folder)
        arrived = [outcome for outcome in outcomes if outcome.status == STATUS_DOWNLOADED]
        fetched_count = len(arrived)
        fetched_bytes = sum(outcome.bytes_written or 0 for outcome in arrived)
    except Exception as error:  # noqa: BLE001 - see the docstring
        server.logger.warning(tr("download.crashed", error="{}: {}".format(
            type(error).__name__, error)))
    finally:
        if http is not None:
            http.close()
    return fetched_count, fetched_bytes


def _announce_download_complete(
    server: PluginServerInterface, count: int, size: int, broadcast: bool = True
) -> None:
    """Say that files landed during a check, and what the admin can do about them.

    Written for the moment, not for the state: the summary that follows describes where things
    stand, while this says something *finished* — and the one thing a reader needs from that is
    the next command, which the summary does not spell out in the same breath. It also names
    the automatic setting when it is on, because on such a server "install them" is already
    handled and telling the admin to do it would be telling them to do nothing.

    The in-game half is deliberately **not** gated on ``report.in_game``. That setting governs
    announcements that an update *exists* — information that is equally true tomorrow, and that
    the admin also gets at their next login. This is news that this server's own files changed
    a moment ago, the same category as the summary of what the last stop installed, which
    reaches the same people the same way. The audience is still the permission-gated one; a
    player who cannot act on it is not told.
    """
    server.logger.info(tr("download.complete", count=count, size=_format_size(size)))
    if _config.download.install_on_stop:
        server.logger.info(tr("download.complete_automatic"))
    else:
        server.logger.info(
            tr("download.complete_manual", command=ROOT_LITERALS[0] + " install")
        )

    players = _online_players_snapshot()
    if not broadcast or not (_server_running(server) and players):
        return

    lines = [Notice(tr("download.complete_in_game", count=count, size=_format_size(size)),
                    "heading")]
    lines.append(
        Notice(
            tr("download.complete_in_game_automatic")
            if _config.download.install_on_stop
            else tr("download.complete_in_game_manual", command=_reply_command),
            "hint",
        )
    )
    for name in _permitted_players(
        server, players, _config.report.in_game_permission
    ):
        _tell_player(server, name, lines)


# --------------------------------------------------------------------------------------
# Installing what was downloaded
# --------------------------------------------------------------------------------------


def _mods_folder(server: PluginServerInterface, config: Config) -> Optional[Path]:
    try:
        return resolve_mods_directory(_working_directory(server), config.server.mods_directory)
    except Exception as error:  # noqa: BLE001 - an unusable path is worth reporting, not raising
        server.logger.warning(tr("install.bad_mods_folder", error=str(error)))
        return None


def _install_paths(
    server: PluginServerInterface, config: Config
) -> Tuple[Optional[Path], Optional[Path]]:
    mods = _mods_folder(server, config)
    downloads, _reason = resolve_download_folder(server, config)
    return mods, downloads


def _write_install_report(server: PluginServerInterface, results) -> None:
    """Record what was replaced, for the next startup and the first admin to log in."""
    installed = [item for item in results if item.status == INSTALL_INSTALLED]
    skipped = [item for item in results if item.status != INSTALL_INSTALLED]
    payload = {
        "version": 1,
        "at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "logged": False,
        "notified": False,
        "installed": [
            {
                "name": item.name,
                "version": item.version,
                "new_file": item.new_file,
                "replaced_file": item.replaced_file,
                "backup_file": item.backup_file,
            }
            for item in installed
        ],
        "skipped": [
            {"name": item.name, "version": item.version, "status": item.status,
             "detail": item.detail}
            for item in skipped
        ],
    }
    path = Path(server.get_data_folder()) / INSTALL_REPORT_FILE_NAME
    try:
        write_json(path, payload)
    except OSError as error:
        server.logger.warning(tr("install.report_failed", error=str(error)))


def _read_install_report(server: PluginServerInterface) -> Optional[Dict[str, Any]]:
    path = Path(server.get_data_folder()) / INSTALL_REPORT_FILE_NAME
    if not path.is_file():
        return None
    data = read_json(path)
    if not isinstance(data, dict) or not isinstance(data.get("installed"), list):
        return None
    return data


def _mark_install_reported(server: PluginServerInterface, data: Dict[str, Any], field: str) -> None:
    data[field] = True
    path = Path(server.get_data_folder()) / INSTALL_REPORT_FILE_NAME
    try:
        write_json(path, data)
    except OSError:
        # Losing the flag means the message may be repeated, which is a far smaller problem
        # than failing the startup it is being written during.
        pass


def _reason_text(family: str, code: str) -> str:
    return _screens_reason_text(family, code, tr)


def _install_summary_lines(data: Dict[str, Any]) -> List[Notice]:
    return _screens_install_summary_lines(data, tr, _reply_command)


def _install_on_stop(server: PluginServerInterface) -> None:
    """Replace installed jars with the builds fetched for them. Runs once the server is down.

    The event is the whole safety story: ``mods/`` is only written while nothing is reading it.
    Everything else this function does — the ledger as the work list, the hash check, the
    ``.old`` backup, the skip on a name clash — exists so that a mistake here costs a log line
    rather than a modpack.

    Two ways in, and the ledger decides which records each covers:

    * ``download.install_on_stop`` — every download this plugin made;
    * ``!!muc install <编号>`` — exactly the ones an admin authorised, which is what makes the
      command work whether or not the automatic setting is on.

    When the automatic setting *is* on, the two are the same instruction and the per-record
    flag is not consulted: an admin who switches the feature on has already said "install what
    you fetch", and honouring only the explicitly named ones would silently contradict that.
    """
    automatic = bool(_config.download.install_on_stop)

    mods, downloads = _install_paths(server, _config)
    if mods is None or downloads is None:
        return

    # Wait briefly for any active manual download thread to finish before touching
    # the download folder or ledger, and skip anything still in flight.
    deadline = time.monotonic() + 2.0
    while True:
        with _inflight_lock:
            inflight = tuple(sorted(_inflight_downloads))
        if not inflight or time.monotonic() >= deadline:
            break
        time.sleep(0.05)

    ledger = DownloadLedger(
        Path(server.get_data_folder()) / DOWNLOAD_LEDGER_FILE_NAME, logger=server.logger
    )
    options = InstallOptions(
        mods_folder=mods,
        downloads_folder=downloads,
        approved_only=not automatic,
        skip_locals=inflight,
    )
    # Asked before anything is written, so a stop with nothing to install leaves no
    # install report behind for the next start to announce.
    if not pending_records(ledger, options.approved_only):
        return
    if not mods.is_dir():
        server.logger.warning(tr("install.no_mods_folder", directory=str(mods)))
        return
    if not downloads.is_dir():
        return

    results = install_pending(
        ledger, options,
        logger=None,   # the summary below is the log; per-file lines would repeat it
    )
    _write_install_report(server, results)
    installed = sum(1 for item in results if item.status == INSTALL_INSTALLED)
    if installed:
        # One line here, the list at the next startup. MCDR is shutting down and nobody is
        # reading the console; the batch is written to a file for the moment somebody is.
        server.logger.info(tr("install.done", count=installed))


def _announce_install_reminder(server: PluginServerInterface) -> None:
    """Say what changed while the server was down, once, at startup."""
    data = _read_install_report(server)
    if data is None or data.get("logged"):
        return
    for notice in _install_summary_lines(data):
        server.logger.info(notice.text)
    _mark_install_reported(server, data, "logged")


def _download_tally(outcomes: Sequence[DownloadOutcome]) -> Dict[str, int]:
    """How many outcomes landed in each bucket, by status. Every bucket is present, even empty.

    One function rather than the same four lines at both places that report a batch — the
    console summary and the reply to a manual ``download all``. They quote the same four
    numbers, and two copies of "which statuses count as what" is how they would eventually
    disagree about it.
    """
    tally = {status: 0 for status in (STATUS_DOWNLOADED, STATUS_ALREADY_PRESENT,
                                      STATUS_SKIPPED, STATUS_FAILED)}
    for outcome in outcomes:
        tally[outcome.status] = tally.get(outcome.status, 0) + 1
    return tally


def _mark_ready_from_outcomes(
    entries: Sequence[UpdateEntry], outcomes: Sequence[DownloadOutcome]
) -> None:
    """Promote entries whose downloads succeeded or were already verified present."""
    ready = {
        outcome.file_name
        for outcome in outcomes
        if outcome.status in (STATUS_DOWNLOADED, STATUS_ALREADY_PRESENT)
    }
    if not ready:
        return
    for entry in entries:
        if entry.file_name in ready and entry.status == STATUS_UPDATE_AVAILABLE:
            entry.status = STATUS_AWAITING_INSTALL


def _log_download_outcomes(
    server: PluginServerInterface,
    report: Report,
    outcomes: Sequence[DownloadOutcome],
    folder: Path,
) -> None:
    """Say what landed, what was already there, and what did not work — and why."""
    if not outcomes:
        return

    counts = _download_tally(outcomes)

    server.logger.info(
        tr(
            "download.summary",
            downloaded=counts[STATUS_DOWNLOADED],
            existing=counts[STATUS_ALREADY_PRESENT],
            failed=counts[STATUS_FAILED],
            skipped=counts[STATUS_SKIPPED],
            folder=str(folder),
        )
    )

    shown = 0
    non_skipped = len(outcomes) - counts[STATUS_SKIPPED]
    for outcome in outcomes:
        if outcome.status == STATUS_SKIPPED:
            continue
        if shown >= DOWNLOAD_LOG_LIMIT:
            server.logger.info(
                tr("download.and_more", count=non_skipped - shown)
            )
            break
        shown += 1
        if outcome.status == STATUS_DOWNLOADED:
            server.logger.info(
                tr("download.line_done", name=outcome.name, size=_format_size(outcome.bytes_written),
                   path=outcome.path)
            )
        elif outcome.status == STATUS_ALREADY_PRESENT:
            server.logger.info(tr("download.line_existing", name=outcome.name, path=outcome.path))
        else:
            server.logger.warning(
                tr("download.line_failed", name=outcome.name, reason=outcome.detail)
            )

    # Skips are summarised rather than listed one by one: on a server where most mods are only
    # that were not eligible, the list would otherwise be the bulk of the output.
    #
    # Ran through ``_reason_text`` because a skip arrives as a code (``no-download-url``), and
    # a code is not something to put in front of an admin. Failures are not: those already
    # carry a sentence, and translating one would flatten the detail that makes it useful.
    skipped_reasons = sorted({_reason_text("download.reason.", outcome.detail) for outcome in outcomes
                              if outcome.status == STATUS_SKIPPED})
    if skipped_reasons:
        server.logger.info(tr("download.skipped_reasons", reasons=", ".join(skipped_reasons)))

    entries_by_file = {entry.file_name: entry for entry in report.entries}
    for outcome in outcomes:
        entry = entries_by_file.get(outcome.file_name)
        if entry is None:
            continue
        if outcome.status == STATUS_DOWNLOADED:
            entry.add_note("note.downloaded", path=outcome.path)
        elif outcome.status == STATUS_ALREADY_PRESENT:
            entry.add_note("note.download_already_present", path=outcome.path)
        elif outcome.status == STATUS_FAILED:
            entry.add_note("note.download_failed", reason=outcome.detail)
        else:
            entry.add_note("note.download_skipped",
                           reason=_reason_text("download.reason.", outcome.detail))


# --------------------------------------------------------------------------------------
# In-game screens (builders live in ``screens.py``)
# --------------------------------------------------------------------------------------


def _title(source: CommandSource, server: Optional[PluginServerInterface] = None) -> None:
    """Open a screen. Every screen starts here, which is what makes them look alike."""
    source.reply(_title_line(server or _server))


def _context_field(report: Report) -> RTextList:
    return _screens_context_field(report, tr)


def _version_hover(entry: UpdateEntry) -> RTextList:
    return _screens_version_hover(entry, tr)


def _detail_link(command: str, hover: str = "") -> RText:
    return _screens_detail_link(command, tr, hover=hover)


def _status_hover(entry: UpdateEntry) -> RTextList:
    return _screens_status_hover(entry, tr)


def _facts_hover(entry: UpdateEntry) -> str:
    return _screens_facts_hover(entry, tr)


def _entry_row(number: Optional[int], entry: UpdateEntry, prefix: str,
               verbose: bool = True, chat_form: bool = True) -> RTextList:
    return _screens_entry_row(number, entry, prefix, tr, verbose=verbose, chat_form=chat_form)


def _reply_index(
    source: CommandSource, report: Report, entries=None, page: int = 1,
    filter_text: str = "", prefix: str = ROOT_LITERALS[0],
) -> None:
    """The numbered listing with a click on every row, and a pager at the bottom.

    The rows and their selection come from ``report.render_index``; this only decorates them.
    Keeping the two apart is what stops the chat reply from being the place where the page
    budget is computed — which it was, briefly, and it came out two lines too long.

    ``filter_text`` is the status the reader narrowed with, carried so the pager's commands
    page within that filter instead of quietly widening to everything.

    Players close with the rule that names the two handles on the rows; a console gets the
    plain rule, because the same sentence would describe hovering and clicking to a terminal.
    """
    is_player = getattr(source, "is_player", False)
    rows, tail, page_info = render_index(
        report,
        tr,
        entries=entries,
        page=page,
        budget=CHAT_PAGE_LINES,
        command=prefix,
        include_text=False,
    )
    _title(source)
    source.reply(_context_field(report))
    for number, entry, _text in rows:
        source.reply(_entry_row(number, entry, prefix, chat_form=is_player))
    _reply_lines(source, tail)
    if page_info is not None and page_info[1] > 1:
        source.reply(_pager_row(page_info[0], page_info[1], filter_text, prefix, source))
    source.reply(_rule_line(_rows_rule_hint() if is_player else ""))


def _pager_row(
    page: int, pages: int, filter_text: str, prefix: str, source: CommandSource
) -> RText:
    return _screens_pager_row(page, pages, filter_text, prefix, source, tr)


def _reply_summary(source: CommandSource, report: Report,
                   prefix: str = ROOT_LITERALS[0]) -> None:
    """The summary as a screen: the same sections the log gets, with clickable rows.

    Sections, headings, truncation and the "and N more" arithmetic all come from
    :func:`report.summarise`, which is also what builds the log form — so the two can disagree
    about colour and about links, which is the point, but not about what happened.

    The project url is not repeated here, and that is deliberate. In the chat it wrapped every
    row onto a second line and could not be clicked; the reading it was meant to serve is one
    button away, which is also where the number the next command needs is. The url is still in
    the log line and in ``last_report.json``, which is where something that fetches files
    automatically would look for it.
    """
    # ``prefix`` is passed down rather than left at its default: this screen's own buttons say
    # ``!!muc info 1`` when that is what the reader typed, and the trailing lines used to answer
    # with ``!!modupdate`` — two aliases in one screenful, one of them a command the reader had
    # not used. The default stays for the callers with no command context.
    _context, blocks, closing = summarise(report, tr, command=prefix)
    numbers = {id(entry): number for number, entry in report.indexed_entries()}
    is_player = getattr(source, "is_player", False)

    _title(source)
    source.reply(_context_field(report))
    for block in blocks:
        if isinstance(block, SummarySection):
            # 有状态的组：标题按状态上色（这就是这一屏的「状态字段」）。没有状态的组（理论上
            # 不存在，分组都带状态）保持白色。
            source.reply(RText(block.heading,
                               _status_colour(block.status) if block.status else RColor.white))
            for entry in block.entries:
                source.reply(_entry_row(numbers.get(id(entry)), entry, prefix, verbose=False,
                                        chat_form=is_player))
            _reply_lines(source, block.trailing)
        else:
            source.reply(RText(block, RColor.gray))
    _reply_lines(source, closing)
    source.reply(_rule_line(_rows_rule_hint() if is_player else ""))


def _reply_detail(
    source: CommandSource, entry: UpdateEntry, prefix: str = ROOT_LITERALS[0]
) -> None:
    """One mod's detail: its versions, its project page, the one action, and its notes.

    The rows come from ``report.entry_detail_rows``, which also decides where the action goes —
    where the download link used to sit. This only turns a row into a reply: a url opens in the
    browser, a command runs, and everything else is text.
    """
    report = _last_report
    number = _number_of(report, entry) if report is not None else None
    action = action_row(entry, number, prefix, tr, delete_allowed=_deletion_allowed())

    _title(source)
    for row in entry_detail_rows(entry, tr, action=action):
        if row.url:
            value = (RText(row.value, RColor.aqua)
                     .set_click_event(RAction.open_url, row.url)
                     .set_hover_text(row.url))
        elif row.command:
            value = (RText(row.value, RColor.aqua)
                     .set_click_event(RAction.run_command, row.command))
        else:
            value = RText(row.value, RColor.white)
        source.reply(RTextList(RText(row.label, RColor.aqua), value) if row.label else value)
    source.reply(_rule_line())


def _notification_lines(report: Report) -> List[Notice]:
    return _screens_notification_lines(report, tr, _reply_command)


def _tell_player(server: PluginServerInterface, player: str, lines: Sequence[Notice]) -> None:
    """Send a few lines to one player, each coloured by what it is for.

    ``server.tell`` rather than a hand-built ``tellraw``: it goes through the active handler's
    own "send message" command (so it is right for whatever handler the server runs, not just
    the vanilla-derived ones), it escapes the payload, and it uses the receiving player's
    preferred language. Delivery is best-effort — the player may have disconnected while a
    check was running.

    The colouring lives here rather than in each builder so the vocabulary stays in one place;
    the *roles* are decided by the builders, which are the only layer that knows whether a
    line is a heading or a row. Until v1.5.0 every one of these messages was painted one
    colour, which made a finished install look exactly as urgent as a broken one.
    """
    if not _server_running(server):
        return
    message = RTextList()
    for index, notice in enumerate(lines):
        if index:
            message.append(RText("\n"))
        message.append(RText(notice.text, _NOTICE_COLOURS.get(notice.role, RColor.yellow)))
    try:
        server.tell(player, message)
    except Exception as error:  # noqa: BLE001 - a failed message must not break anything
        server.logger.debug("could not message {}: {}".format(player, error))


def _online_players_snapshot() -> List[str]:
    with _online_players_lock:
        return sorted(_online_players)


def _notify_in_game(server: PluginServerInterface, report: Report) -> None:
    """Send a short notification to the online players who are allowed to see it.

    Only players already tracked as online from join/leave events are targeted, and only
    those whose MCDR permission level is high enough — broadcasting to everybody would
    train players to ignore the message.
    """
    players = _online_players_snapshot()
    if not (_server_running(server) and players):
        return

    lines = _notification_lines(report)
    permitted = _permitted_players(
        server, players, _config.report.in_game_permission
    )
    for name in permitted:
        _tell_player(server, name, lines)


def _permitted_players(
    server: PluginServerInterface, players: Sequence[str], required: int
) -> List[str]:
    """The players among ``players`` whose MCDR permission level reaches ``required``.

    The threshold is a parameter rather than read from the config inside, because the two
    callers genuinely mean different things: ``notify_in_game_permission`` is "who may be
    told about updates", while ``report.admin_permission`` is "who counts as an admin worth
    waking up for". Folding them into one setting would make the option that is no longer
    read look like it still works.

    A permission lookup can throw for a player MCDR does not know about (a name that never
    joined, or a permission file mid-edit), so each one is guarded individually: one
    unresolvable name must not stop the others from being told.
    """
    threshold = max(0, int(required))
    permitted: List[str] = []
    for name in players:
        try:
            if server.get_permission_level(name) >= threshold:
                permitted.append(name)
        except Exception as error:  # noqa: BLE001 - an unknown player is simply skipped
            server.logger.debug("no permission level for {}: {}".format(name, error))
    return permitted


def _admin_join_worker(server: PluginServerInterface, player: str) -> None:
    """Check if needed, then message the admin who just came online.

    Two decisions worth stating, because neither is obvious:

    * **A recent report is reused rather than re-run.** The point is for the admin to *learn*
      about mod updates when they log in, so an answer from ten minutes ago serves that goal
      better than a fresh scan: it arrives instantly instead of after a full read of ``mods/``,
      and three admins logging in together do not each fire a round of API calls. The window
      is ``report.reuse_report_minutes``; set it to ``0`` to always re-check.
    * **A check that could not start still answers.** If another check holds the lock, the
      admin gets the previous report with its age, which beats silence.
    """
    if _stop_event.is_set():
        return

    report = _last_report
    window_minutes = max(0, int(_config.report.reuse_report_minutes))
    age = report.age_seconds() if report is not None else None
    # Age is not the only question: a report carried across a restart, or a mods folder that
    # has been pointed somewhere else since, describes a server this admin is not on.
    reused = (
        report is not None
        and age is not None
        and 0 < age <= window_minutes * 60
        and _report_still_applies(report, _config, server)
    )

    if not reused:
        # No broadcast here: the admin who just joined is about to get the same figures in
        # their own message, and everyone else online was told when the previous check ran.
        fresh = _run_check(server, announce_clean=not _config.report.updates_only,
                           broadcast=False)
        if fresh is not None:
            report, age, reused = fresh, 0.0, False

    if _stop_event.is_set():
        return

    # What the last stop replaced comes first: it is news about this server's own files, and
    # the admin is the only one who can act on it. Sent once, then marked so the next admin
    # does not get the same list again.
    install = _read_install_report(server)
    if install is not None and not install.get("notified"):
        # The summary carries its own header, so no second one is added here: two headings for
        # one list is how a message starts looking like the plugin talking to itself.
        _tell_player(server, player, _install_summary_lines(install))
        _mark_install_reported(server, install, "notified")

    if report is None:
        _tell_player(server, player, [Notice(tr("check.admin_join_no_report"), "hint")])
        return

    lines = [Notice(tr("check.admin_join_header", version=report.server.describe()), "heading")]
    lines.extend(_notification_lines(report))
    if reused:
        lines.append(
            Notice(tr("check.admin_join_reused", minutes=int((age or 0) // 60), command=_reply_command), "hint")
        )
    _tell_player(server, player, lines)


def on_player_joined(server: PluginServerInterface, player: str, info: Any) -> None:
    with _online_players_lock:
        _online_players.add(player)

    if not (_config.enabled and _config.report.on_admin_join):
        return

    # The permission check is cheap and happens here; the check itself goes to its own thread,
    # because this runs on MCDR's event thread and a check reads and hashes every jar.
    if not _permitted_players(server, [player], _config.report.admin_permission):
        return

    threading.Thread(
        target=_admin_join_worker,
        args=(server, player),
        name="mod_update_checker_admin_join",
        daemon=True,
    ).start()


def on_player_left(server: PluginServerInterface, player: str) -> None:
    with _online_players_lock:
        _online_players.discard(player)


def _server_running(server: PluginServerInterface) -> bool:
    """Whether the server is up — failing **open**, which is the whole point of this function.

    Everything sent to players goes through here: the join notification, the download notice,
    the cleanup reminder and ``_tell_player`` itself. Returning ``False`` on an exception is
    therefore not a safe default but a silent mute button: one transient error inside
    ``is_server_running`` and *every* in-game message disappears with nothing in the log. So a
    failed probe keeps the last answer that was actually observed, and starts from ``True`` —
    the worst case of being wrong that way is one ``execute`` that MCDR refuses while the server
    is stopped, which it says out loud, against notifications that vanish without a word.

    The last answer is module state and therefore reset by a plugin reload, which is the right
    direction to reset it in: reloading is what an admin does when they want to hear from the
    plugin again.
    """
    global _last_server_running
    probe = getattr(server, "is_server_running", None)
    if not callable(probe):
        # No such API at all: nothing to go on, and the optimistic answer is the one that keeps
        # notifications working. (Every MCDR this plugin supports has it.)
        return _last_server_running
    try:
        running = bool(probe())
    except Exception as error:  # noqa: BLE001 - the direction of the fallback is the decision
        server.logger.debug(
            "is_server_running() failed ({}: {}); assuming the last known state ({})".format(
                type(error).__name__, error, _last_server_running
            )
        )
        return _last_server_running
    _last_server_running = running
    return running


# --------------------------------------------------------------------------------------
# Scheduling
#
# Three threads, one event, and one rule: ``_stop_event`` means "the server is stopping", and
# something that notices it must stop on its own. Everything that waits also checks it — the
# interval loop, the startup delay, ``_run_check``'s two checkpoints and the admin-on-join
# worker — and ``on_server_startup`` clears it again, because a server that stops and starts
# without a reload would otherwise never be checked again.
# --------------------------------------------------------------------------------------


def _start_interval_scheduler(server: PluginServerInterface) -> None:
    """One daemon thread that owns the periodic check.

    A daemon thread rather than MCDR's ``schedule_task``: the loop has to be cancellable on
    unload, and it must not accumulate another thread every time the plugin is reloaded.

    The after-startup check is *not* here — it lives in ``on_server_startup`` so that
    restarting the server through MCDR triggers it again, which is exactly when an admin
    wants to know whether the mods they just swapped in are current.
    """
    global _scheduler_thread
    # Cleared here, not only in on_load: ``!!modupdate reload`` reuses this module and stops
    # the old thread first, so a stale set event would make the new loop exit immediately and
    # silently kill interval checking until the next MCDR restart.
    _stop_event.clear()

    interval_hours = max(0, int(_config.check.interval_hours))
    if not _config.enabled or interval_hours <= 0:
        return

    def loop() -> None:
        server.logger.info(tr("console.interval_enabled", hours=interval_hours))
        while not _stop_event.wait(interval_hours * 3600):
            _run_check(server, announce_clean=not _config.report.updates_only)

    _scheduler_thread = threading.Thread(
        target=loop, name="mod_update_checker_scheduler", daemon=True
    )
    _scheduler_thread.start()


def _schedule_startup_check(server: PluginServerInterface) -> None:
    """Run one check a little while after the server finishes starting."""
    delay = max(0, int(_config.check.start_delay_seconds))
    if delay:
        server.logger.info(tr("console.check_scheduled", seconds=delay))

    def once() -> None:
        if _stop_event.wait(delay):
            return
        _run_check(server, announce_clean=not _config.report.updates_only)

    threading.Thread(
        target=once, name="mod_update_checker_startup_check", daemon=True
    ).start()


def _stop_scheduler() -> None:
    """Ask the interval thread to finish, and wait briefly for it.

    Safe to call twice, and safe when nothing is running — which a reload needs, because it
    reaches here twice: MCDR's ``__reload_ready_plugins`` calls ``__unload_plugin`` first (which
    dispatches ``PLUGIN_UNLOADED`` and calls ``plugin.unload()``) and then hands the old module
    to the new one's ``on_load``, which stops it again. The second call finds the event already
    set and the thread already joined.
    """
    global _scheduler_thread
    _stop_event.set()
    thread = _scheduler_thread
    if thread is not None and thread.is_alive():
        thread.join(timeout=2.0)
    _scheduler_thread = None


def _resume_after_stop(server: PluginServerInterface) -> None:
    """Put periodic checking back after a server stop, and only then.

    ``on_server_stop`` sets ``_stop_event``, which is also what ends the interval loop — so
    without this a server that stops and starts again *without* a plugin reload would never run
    another periodic check, and the startup check would be skipped too (its ``wait`` returns
    immediately). That would be a worse bug than the one the stop event fixes.

    The event is cleared first and the thread is only started when there is none: the loop may
    still be alive for a moment after the stop (it wakes on the event, then exits), and clearing
    the event is exactly what makes that loop carry on instead of dying. Starting a second
    scheduler while it is alive would double every periodic check.
    """
    _stop_event.clear()
    thread = _scheduler_thread
    if thread is not None and thread.is_alive():
        return
    _start_interval_scheduler(server)


# --------------------------------------------------------------------------------------
# Commands
#
# One entry point per subcommand, then the two halves of the ones that act on files: the backup
# commands (stage a plan, re-derive it at ``confirm``) and the two-step download / install
# actions. The permission gate reads the config **when the command is typed**, not when it was
# registered, so changing the level takes effect without a reload.
#
# ``!!help`` needs no such treatment, and that is deliberate rather than an omission: the entry
# is registered at permission 0 and states the required level in its own text, so re-reading the
# config cannot make it stale. See ``_register_commands``.
# --------------------------------------------------------------------------------------


#: The alias to name when a message tells the reader to type a command.
#:
#: Two aliases are registered (``ROOT_LITERALS``), so every message that spells one out is
#: telling half the readers about a command they did not type — ``!!muc list`` replied with
#: ``!!modupdate info 1``, in the same screenful as its own ``!!muc`` buttons. Messages that
#: already took a ``command`` parameter were fixed one at a time; these are the ones whose
#: producers are shared between the command path and the event paths (the join notice, the
#: post-download broadcast, the rendered report), which have no ``prefix`` to pass down.
#:
#: A module-level "which alias is being answered" is the honest shape for that: it is set by the
#: command dispatcher from the literal that was actually typed, and everything rendered while
#: that command runs picks it up. Event-driven messages run with whatever was last typed, which
#: is harmless — they are pointers, not identifiers — and keeps this from turning into a
#: ``prefix`` parameter threaded through a dozen unrelated helpers.
_reply_command: str = ROOT_LITERALS[0]


def _has_permission(source: CommandSource) -> bool:
    try:
        return source.has_permission(max(0, int(_config.command_permission_level)))
    except Exception:  # noqa: BLE001 - a source without permissions is denied
        return False


def _set_reply_command(prefix: str) -> None:
    """Remember which alias is being answered, for the messages that name one.

    Called from the command tree's ``requires`` hook, which MCDR runs once per command before the
    callback — so the value is in place for everything the callback renders, including the
    helpers that have no ``prefix`` of their own.
    """
    global _reply_command
    _reply_command = prefix


def _permit(source: CommandSource, prefix: str) -> bool:
    """The gate on the command tree: record the alias, then check the permission level.

    Wrapped in one function so every command — including the bare ``!!muc`` — passes through the
    recording, and so ``_has_permission`` stays a plain predicate that a test can call.
    """
    _set_reply_command(prefix)
    return _has_permission(source)


def _denied(_source: CommandSource) -> str:
    return tr("command.permission_denied", level=_config.command_permission_level)


def _show_summary(source: CommandSource, prefix: Optional[str] = None) -> None:
    """``summary`` — the last check as a screen, without running anything.

    This used to be what the bare command did. Since the bare command is the help page (the
    project convention), this is how the stored result is read back on demand.
    """
    active = prefix or _reply_command
    if _last_report is None:
        source.reply(tr("command.no_report_yet", command=active))
        return
    _reply_summary(source, _last_report, prefix=active)


def _is_page_number(text: str) -> bool:
    """Whether ``text`` is a page number — that is, whether ``int()`` will accept it.

    ``str.isdecimal``, not ``str.isdigit``. ``isdigit`` is also true for characters that look
    like digits and are not: ``²`` (U+00B2), ``⑨`` (U+2468), ``½``. ``int()`` refuses all of
    them, so ``!!muc list ²`` raised ``ValueError`` inside a command callback — and MCDR logs a
    callback exception without replying to its source, so the player got silence and the only
    record was a traceback on the console. Pasted text makes this easy to hit by accident.

    The two predicates agree on everything ``int()`` accepts, which is why the check can be
    stated as "is this convertible" rather than as a list of exceptions.
    """
    return bool(text) and text.isdecimal()


def _show_list(source: CommandSource, raw: str = "", prefix: str = ROOT_LITERALS[0]) -> None:
    """``list [状态] [页码]`` — the numbered index, optionally filtered and paged.

    Two optional words in one argument, told apart by shape rather than by position: a status
    name narrows the rows, a plain number picks the page (``list 2``), and ``list awaiting_install
    2`` does both — the number last, because that is where the pager buttons put it. A status is
    never a number, so there is nothing to disambiguate.

    Numbers keep their full-list meaning when a filter is on: numbering the filtered set would
    make a click ambiguous, since the same number would mean different mods depending on which
    command produced the row. One numbering means a number always identifies a mod.
    """
    tokens = (raw or "").split()
    page = 1
    # ``isdecimal`` rather than ``isdigit``: ``²`` and ``⑨`` are digits to ``isdigit`` and not to
    # ``int()``, so the callbacks below raised ``ValueError`` out of a command — and MCDR logs a
    # callback exception without replying, so the player saw nothing at all. See
    # ``_page_number``, which every paginated command goes through.
    if tokens and _is_page_number(tokens[-1]):
        page = int(tokens.pop())
    status_text = " ".join(tokens).strip()
    wanted = status_text.lower()
    # The typo is answered first, report or no report: telling a reader with a misspelled
    # status that no check has run yet would send them to fix the wrong thing.
    if wanted and wanted not in ALL_STATUSES:
        source.reply(
            tr("command.unknown_status", value=status_text, options=", ".join(ALL_STATUSES))
        )
        return
    if _last_report is None:
        source.reply(tr("command.no_report_yet", command=_reply_command))
        return

    entries = _last_report.by_status(wanted) if wanted else None
    _reply_index(source, _last_report, entries=entries, page=page,
                 filter_text=wanted, prefix=prefix)


def _resolve_handle(
    source: CommandSource,
    report: Report,
    text: str,
    prefix: str = ROOT_LITERALS[0],
    action: str = "info",
) -> Optional[UpdateEntry]:
    """Look up what the admin typed, and explain it when that fails.

    The three failures get three sentences, because they lead to three different next actions:
    a number past the end of the list means "look at the list again", an ambiguous handle means
    "type more of it" — and the names that matched are offered as clickable completions, which
    is the in-game stand-in for tab completion — and an unknown one means "that mod is not in
    this report". A single "not found" would leave the reader guessing which of the three they
    hit.

    ``prefix`` and ``action`` are used only for those completion buttons: clicking one **fills
    the input box** with ``!!muc download Sodium`` rather than running it, because the reader
    is mid-sentence and may still want to edit before pressing enter.
    """
    entry, reason = report.resolve_handle(text)
    if entry is not None:
        return entry
    if reason == "out-of-range":
        source.reply(tr("command.handle.out_of_range", value=text,
                        count=len(report.entries), command=prefix))
    elif reason == "ambiguous":
        _reply_ambiguous(source, report, text, prefix, action)
    else:
        source.reply(tr("command.info.unknown", value=text))
    return None


def _reply_ambiguous(
    source: CommandSource, report: Report, text: str, prefix: str, action: str
) -> None:
    """Name the mods a handle could have meant, and offer them as clickable completions.

    The clickable row is only sent to a player. In the console the names are already spelled
    out in the sentence above it, and ``[Sodium]`` with nothing to click is one more line to
    read past — the same reason the console never got the listing's buttons.
    """
    candidates = report.ambiguity_candidates(text)
    names = [entry.name for entry in candidates]
    source.reply(
        tr("command.handle.ambiguous", value=text, count=len(names),
           names=", ".join(names[:AMBIGUOUS_NAMES]))
    )
    if not getattr(source, "is_player", False):
        return
    row = RTextList()
    for index, name in enumerate(names[:AMBIGUOUS_NAMES]):
        if index:
            row.append(RText("  "))
        row.append(
            RText("[{}]".format(name), RColor.aqua).set_click_event(
                RAction.suggest_command, "{} {} {}".format(prefix, action, name)
            )
        )
    source.reply(row)


def _show_info(source: CommandSource, target: str, prefix: str = ROOT_LITERALS[0]) -> None:
    """``info <编号|Mod 名|mod id|文件名>`` — one mod's version change, links and notes."""
    if _last_report is None:
        source.reply(tr("command.no_report_yet", command=_reply_command))
        return
    text = (target or "").strip()
    if not text:
        source.reply(tr("command.info.usage", command=_reply_command))
        return
    entry = _resolve_handle(source, _last_report, text, prefix=prefix, action="info")
    if entry is None:
        return
    _reply_detail(source, entry, prefix=prefix)


# --------------------------------------------------------------------------------------
# 旧版备份（.old）
# --------------------------------------------------------------------------------------
#
# An install never deletes the jar it replaces; it renames it to ``<name>.jar.old``. That is
# the rollback path, and it is worth keeping for a while — but not forever, and a folder that
# has been updated monthly for a year is carrying a year of superseded jars nobody will rename
# back.
#
# These two commands are the only place in the plugin that ever removes something from
# ``mods/``, and the safety model is two rules, in this order:
#
#   1. ``cleanup.allow_delete`` — off by default, and nothing is removed while it is. It gates
#      the commands, the confirmation, and the reminder, from one reader (``_deletion_allowed``)
#      so the three cannot drift apart.
#   2. ``cleanup.is_backup_name`` — a name this plugin did not create is refused, and refused
#      again at the moment of deletion rather than only when the plan was drawn up.
#
# Both forms are staged and confirmed, including the one that names a single file. Naming it is
# unambiguous, but this is the one irreversible thing an admin can ask for here: the file being
# removed is the one that exists to be renamed back. Printing the plan first is also where a
# mistyped number gets caught.


def _deletion_allowed() -> bool:
    """Whether this plugin may remove anything from ``mods/`` at all.

    One reader, three call sites — the two commands, the confirmation that carries out what they
    staged, and the reminder. They have to agree: a gate on the command but not on the
    confirmation would let an admin who staged a plan and then switched the option off still
    delete the files, which is exactly the thing the option exists to prevent.
    """
    return bool(_config.cleanup.allow_delete)


def _refuse_deletion(source: CommandSource, prefix: Optional[str] = None) -> None:
    """Say no, and name the exact option and file that would change the answer.

    Not a bare refusal: "you may not" without "here is how you may" reads like a bug, and the
    next thing an admin does is go looking through the source. The path is the same one
    ``!!muc status`` prints, so it can be opened directly.
    """
    server = _server
    active = prefix or _reply_command
    source.reply(tr("command.delete.disabled"))
    source.reply(
        tr(
            "command.delete.disabled_hint",
            option="cleanup.allow_delete",
            path=_config_path(server) if server is not None else CONFIG_FILE_NAME,
            command=active + " reload",
        )
    )


def _backups_now(server: Optional[PluginServerInterface]) -> List[Backup]:
    """Every ``.old`` backup in the mods folder, read fresh from the directory.

    From the directory rather than from the last report, and that is the point: a report is a
    snapshot that can be a day old, and every decision about deleting has to be about what is
    actually in the folder at the moment the decision is carried out.
    """
    if server is None:
        return []
    folder = _mods_folder(server, _config)
    return list_backups(folder) if folder is not None else []


def _expired_now(server: Optional[PluginServerInterface]) -> List[Backup]:
    """The backups old enough that the plugin would offer to remove them."""
    return expired(_backups_now(server), _config.cleanup.max_age_days)


def _backups_for(kind: str, folder: Any) -> List[Backup]:
    """The set one bulk deletion is about: everything, or only what is past the threshold.

    The two bulk forms ask different questions — ``cleanup`` means "the expired ones",
    ``delete all`` means "all of them" — and the difference has to survive the trip back to the
    confirmation, which re-derives the set from the folder to notice a change since the plan was
    printed. One shared selector would make ``delete all`` silently narrow to the expired ones
    on the way to ``confirm``: the admin would be confirming a set they were never shown, which
    is exactly what the re-derivation exists to prevent.
    """
    backups = list_backups(folder) if folder is not None else []
    if kind == _KIND_DELETE_ALL:
        return backups
    return expired(backups, _config.cleanup.max_age_days)


#: What lays the same plan out again, per bulk kind — the sentence a stale plan points at.
_BULK_DELETE_RETRY = {
    _KIND_DELETE_EXPIRED: "cleanup",
    _KIND_DELETE_ALL: "delete all",
}


def _forget_backups(gone: Iterable[str]) -> None:
    """Drop the entries for backups that are no longer on disk from the last report.

    The listing, the detail view and the summary all render *the report* — a snapshot from the
    last check — and that snapshot still held the file this plugin had just deleted. Seen in a
    real run: ``delete`` → "已删除 …" → the row is still there, with its number and its size, so
    the admin deletes it again and the second attempt ends in "已经不在了". The plugin was
    offering to act on a file it had removed itself, three times in a row.

    The stored report is rewritten too, quietly: without that, the next start reads the ghost
    back out of ``last_report.json`` and the listing resurrects it. Quietly because this is
    housekeeping after a command, not a check result — the line ``_write_report_files`` normally
    logs belongs to "a check just finished".
    """
    report = _last_report
    server = _server
    names = {name for name in gone}
    if report is None or not names:
        return
    kept = [entry for entry in report.entries if entry.file_name not in names]
    if len(kept) == len(report.entries):
        # Nothing in the report described these files — a backup that was deleted by hand, or a
        # report from before they existed. Not worth a write.
        return
    report.entries = kept
    if server is not None and _config.report.write_file:
        _write_report_files(server, report, announce=False)


def _backup_line(file_name: str, size_bytes: int, age_days: int) -> str:
    return _screens_backup_line(file_name, size_bytes, age_days, tr)


def _manual_delete(source: CommandSource, handle: str, prefix: str) -> None:
    """``delete <文件名|编号>`` — stage the removal of one backup.

    First thing checked is ``cleanup.allow_delete``, before even the argument: an admin who
    typed the command on a server where deletion is off should learn that, not be walked
    through the syntax of something that will refuse to run either way.
    """
    if not _deletion_allowed():
        _refuse_deletion(source, prefix)
        return

    report = _last_report
    if report is None:
        source.reply(tr("command.no_report_yet", command=_reply_command))
        return
    text = (handle or "").strip()
    if not text:
        source.reply(tr("command.delete.usage", command=prefix,
                        cleanup="{} cleanup".format(prefix)))
        return
    if text.lower() == ALL_TARGET:
        # The bulk form, on the same word the other two verbs use. ``all`` is a reserved word
        # here for the same reason it is there: it means "every backup", even on a server that
        # happens to have a mod called ``all`` — that one is still reachable by its number.
        _manual_delete_all(source, prefix)
        return

    entry = _resolve_handle(source, report, text, prefix=prefix, action="delete")
    if entry is None:
        return
    if entry.status != STATUS_OLD_BACKUP:
        # A real number and a real file, but not one this plugin put there. Explained in full:
        # a bare refusal reads like a bug, and the next question is always "then what may I
        # delete".
        source.reply(tr("command.delete.not_a_backup", name=entry.file_name))
        return

    lines = [
        tr("command.cleanup.plan_header", count=1, size=_format_size(entry.size_bytes)),
        _backup_line(entry.file_name, entry.size_bytes, entry.age_days),
        tr("command.cleanup.plan_undo"),
        _confirm_ask(prefix),
    ]
    _stage_action("delete", source, report, entry, lines)


def _manual_cleanup(source: CommandSource, prefix: str) -> None:
    """``cleanup`` — stage the removal of every expired backup.

    The age threshold is the thing an admin actually reasons about ("keep a month of
    rollbacks"), so it is what picks the set. ``cleanup.enabled`` decides only whether the
    plugin raises the subject on its own; asking for it by name works without it — the same
    split as ``download``, where automatic behaviour needs a switch and a command does not.

    ``cleanup.allow_delete`` is a different kind of switch and is checked first: it is not about
    when to speak up but about whether this plugin may remove anything at all, so it gates the
    command itself.
    """
    if not _deletion_allowed():
        _refuse_deletion(source, prefix)
        return

    server = _server
    backups = _backups_now(server)
    if not backups:
        source.reply(tr("command.cleanup.empty"))
        return

    days = max(0, int(_config.cleanup.max_age_days))
    expired_now = expired(backups, days)
    if not expired_now:
        # "Nothing matched the threshold" is the answer an admin gets on their *first* run of
        # this command — backups are young by definition — so the message says how old the
        # oldest one is and what the two ways forward are. A bare "nothing to do" leaves the
        # reader to work out that the threshold is a number they can change.
        #
        # ``backups[0]`` is the oldest: ``list_backups`` sorts by age.
        source.reply(tr("command.cleanup.none", days=days, count=len(backups),
                        oldest=backups[0].age_days))
        source.reply(tr("command.cleanup.none_hint", command=prefix))
        return

    _stage_backup_plan(_KIND_DELETE_EXPIRED, source, expired_now, "command.cleanup.plan_header",
                       prefix)


def _manual_delete_all(source: CommandSource, prefix: str) -> None:
    """``delete all`` — stage the removal of every backup, expired or not.

    The bulk form of ``delete``, and the difference from ``cleanup`` is exactly one thing: this
    one does not look at ``cleanup.max_age_days``. ``cleanup`` is the safe bulk command — it
    keeps a month of rollbacks, which is what the threshold is for; this is the one an admin
    reaches for when the point is to clear the pile out.

    Same two steps as everything else. The plan lists every file with its size and age, which is
    where "that one is from yesterday, I want to keep it" gets caught — and it is the reason
    this can afford to ignore the threshold: the admin sees the whole set, by name, before
    anything is removed.
    """
    if not _deletion_allowed():
        _refuse_deletion(source, prefix)
        return

    backups = _backups_now(_server)
    if not backups:
        source.reply(tr("command.cleanup.empty"))
        return
    _stage_backup_plan(_KIND_DELETE_ALL, source, backups, "command.delete.all_header", prefix)


def _stage_backup_plan(kind: str, source: CommandSource, files: Sequence[Backup],
                       header_key: str, prefix: str) -> None:
    """Print the plan for a bulk deletion and stage it, whatever picked the set.

    Shared by ``cleanup`` and ``delete all``: they differ in *which* backups they are about, and
    nothing else. Two copies of the rows, the truncation and the ask-for-confirmation would be
    two chances for one of them to stop asking.
    """
    lines = [tr(header_key, count=len(files), size=_format_size(total_bytes(files)))]
    lines.extend(_backup_line(item.file_name, item.size_bytes, item.age_days)
                 for item in files[:CLEANUP_PLAN_ROWS])
    if len(files) > CLEANUP_PLAN_ROWS:
        lines.append(tr("command.cleanup.plan_more", count=len(files) - CLEANUP_PLAN_ROWS))
    lines.append(tr("command.cleanup.plan_undo"))
    lines.append(_confirm_ask(prefix))
    _stage_batch(kind, source, [item.file_name for item in files], lines)


def _stage_cleanup_notice(files: Sequence[str]) -> bool:
    """Stage the cleanup plan with no command behind it — the reminder's half of the flow.

    ``False`` when something is already staged. A reminder must never clobber a plan an admin
    is halfway through confirming: it is not an instruction from a person, and the one thing
    worse than not staging it is replacing "install these three" with "delete those two".

    ``requester`` is empty, which no command source ever produces (see ``_requester``). It
    means "whoever reads this may confirm it" — the notice is addressed to the server's admins
    rather than to one of them.
    """
    global _pending_action
    with _pending_lock:
        now = time.monotonic()
        if _pending_action is not None and now <= _pending_action["deadline"]:
            return False
        _pending_action = {
            "kind": _KIND_DELETE_EXPIRED,
            "files": sorted(files),
            "requester": "",
            "deadline": now + CONFIRM_TIMEOUT_SECONDS,
        }
    return True


def _announce_cleanup(server: PluginServerInterface, broadcast: bool = True) -> None:
    """Bring the expired backups up, once per check, when the feature is on.

    Not part of the summary, and not gated on ``report.updates_only``: this is housekeeping,
    not a check result, and folding it into a report that most servers print as a single line
    is the same as not saying it. It is gated on ``cleanup.enabled`` instead — the switch that
    means "I want to hear about this" — and that one sits behind ``cleanup.allow_delete``:
    a reminder whose only next step is a refused command is worse than silence, because it
    teaches the admin that the plugin's instructions do not work.

    The plan is staged when the slot is free, so that the sentence the admin reads ("type
    ``!!muc confirm`` to delete them") is true when they read it, rather than true only in the
    120 seconds after some unrelated event. When the slot is busy the notice says so and names
    the command that stages the plan, which is the honest version of the same sentence.
    """
    if not _deletion_allowed() or not _config.cleanup.enabled:
        return
    expired_now = _expired_now(server)
    if not expired_now:
        return

    days = max(0, int(_config.cleanup.max_age_days))
    size = _format_size(total_bytes(expired_now))
    staged = _stage_cleanup_notice([item.file_name for item in expired_now])

    # The sentence names two different commands, so it takes two arguments: ``{command}`` is the
    # confirm that carries this plan out, and ``{list_command}`` is how to look at the files
    # before saying yes. Both are spelled with the prefix that was configured rather than the
    # canonical alias, which is what the rest of the catalogue does (see ``command.help.usage``).
    command = ROOT_LITERALS[0] + " confirm"
    list_command = ROOT_LITERALS[0] + " list old_backup"
    stage_command = ROOT_LITERALS[0] + " cleanup"

    server.logger.info(tr("cleanup.notice", count=len(expired_now), days=days, size=size))
    server.logger.info(
        tr("cleanup.notice_confirm", command=command, list_command=list_command)
        if staged
        else tr("cleanup.notice_stage", command=stage_command)
    )

    players = _online_players_snapshot()
    if not broadcast or not (_server_running(server) and players):
        return
    notice = [
        Notice(tr("cleanup.notice", count=len(expired_now), days=days, size=size), "action"),
        Notice(
            tr("cleanup.notice_confirm", command=command, list_command=list_command)
            if staged
            else tr("cleanup.notice_stage", command=stage_command),
            "hint",
        ),
    ]
    for name in _permitted_players(
        server, players, _config.report.in_game_permission
    ):
        _tell_player(server, name, notice)


def _confirmed_delete(source: CommandSource, entry: UpdateEntry) -> None:
    """Remove the one backup ``delete`` staged, if it is still there."""
    server = _server
    if server is None:
        return
    folder = _mods_folder(server, _config)
    backups = list_backups(folder) if folder is not None else []
    target = next((item for item in backups if item.file_name == entry.file_name), None)
    if target is None:
        # Deleted by hand between the two commands. Not an error, and not worth inventing a
        # failure for.
        source.reply(tr("command.cleanup.gone", file=entry.file_name))
        return

    results = remove_backups(folder, [target])
    for result in results:
        source.reply(
            tr("command.cleanup.deleted_one", file=result.file_name,
               size=_format_size(target.size_bytes))
            if result.removed
            else tr("command.cleanup.failed_one", file=result.file_name, detail=result.detail)
        )
    _forget_backups([result.file_name for result in results if result.removed])


def _confirm_cleanup(source: CommandSource, pending: Dict[str, Any], prefix: str) -> None:
    """Carry out a staged cleanup, after re-deriving the set from the folder.

    Re-derived rather than reused, and compared as a set rather than counted — the rule the two
    bulk commands follow, for the same reason: a backup added or removed between the notice and
    the confirmation means the admin agreed to a different set than the one about to be acted
    on, and running the intersection would report success over work that was not done.
    """
    server = _server
    if server is None:
        return
    folder = _mods_folder(server, _config)
    doomed = _backups_for(pending["kind"], folder)
    if sorted(item.file_name for item in doomed) != pending["files"]:
        source.reply(tr("command.action.stale_cleanup",
                        command="{} {}".format(prefix,
                                               _BULK_DELETE_RETRY[pending["kind"]])))
        return

    removed_names = set()
    failures: List[str] = []
    for result in remove_backups(folder, doomed):
        if result.removed:
            removed_names.add(result.file_name)
        else:
            failures.append(result.file_name)
    freed = sum(item.size_bytes for item in doomed if item.file_name in removed_names)
    _forget_backups(removed_names)

    source.reply(tr("command.cleanup.done", count=len(removed_names),
                    size=_format_size(freed)))
    if failures:
        source.reply(tr("command.cleanup.failed", count=len(failures),
                        names=", ".join(sorted(failures)[:AMBIGUOUS_NAMES])))


# --------------------------------------------------------------------------------------
# Fetching and installing one mod, on demand
#
# The same two steps the automatic path takes, but for a single mod the admin names, and
# available whether or not the automatic halves are switched on. Both end in something awkward
# to undo — one spends bandwidth, the other plans a change to ``mods/`` that happens while
# nobody is watching — so neither acts on the first command: ``!!muc download 3`` and
# ``!!muc install 3`` stage a plan, and ``!!muc confirm`` carries it out.
# --------------------------------------------------------------------------------------


def _requester(source: CommandSource) -> str:
    """A stable name for whoever typed a command.

    The console has no player name, and giving it the empty string would collide with a player
    whose name failed to resolve — so it gets a name of its own. Nothing is sent to it; the
    value only ever decides whose ``!!muc confirm`` matches.
    """
    player = getattr(source, "player", "")
    return str(player) if getattr(source, "is_player", False) and player else "<console>"


def _number_of(report: Report, entry: UpdateEntry) -> Optional[int]:
    """The listing's number for an entry, so a reply can name the handle to type next."""
    for number, candidate in report.indexed_entries():
        if candidate is entry:
            return number
    return None


def _clear_pending() -> None:
    """Throw away whatever is staged, without carrying it out.

    Not part of the confirm path any more — :func:`_take_pending` consumes the plan by taking it
    out, and a second clear after that would be clearing air. What is left here are the two
    moments where dropping a plan is the *point*: a config reload (the plan was shown with
    settings that no longer hold) and a server stop (a plan is something to act on now, not at
    some later stop).
    """
    global _pending_action
    with _pending_lock:
        _pending_action = None


def _confirm_ask(prefix: str) -> RTextList:
    return _screens_confirm_ask(prefix, tr)


def _stage_action(
    kind: str, source: CommandSource, report: Report, entry: UpdateEntry, lines: Sequence[str]
) -> None:
    """Remember what ``!!muc confirm`` is about to do, and print the plan it will carry out.

    The file name is stored alongside the number on purpose. A check can finish between the two
    commands, and the numbers of the new report are a new mapping — so the confirmation
    re-resolves the handle and refuses if it no longer points at the same mod. A number that
    quietly started meaning something else is precisely the mistake the two steps exist to make
    impossible.
    """
    global _pending_action
    with _pending_lock:
        now = time.monotonic()
        superseded = (
            _pending_action is not None and now <= _pending_action["deadline"]
        )
        _pending_action = {
            "kind": kind,
            "number": _number_of(report, entry),
            "file_name": entry.file_name,
            "mod_id": entry.mod_id,
            "requester": _requester(source),
            "deadline": now + CONFIRM_TIMEOUT_SECONDS,
        }
    if superseded:
        source.reply(tr("command.action.superseded"))
    _reply_lines(source, lines)


def _stage_batch(
    kind: str, source: CommandSource, files: Sequence[str], lines: Sequence[str]
) -> None:
    """``_stage_action`` for the bulk commands: the payload is a set of file names.

    Names rather than numbers, for the same reason the single form stores one: a check can
    finish between stage and confirm, and the whole batch is re-derived from the current report
    before anything happens. A number that moved is one problem; a batch that silently grew or
    shrank is worse, because it either spends bandwidth the admin never agreed to or leaves out
    part of what they did. Comparing names is what makes "the same mods" mean the same thing
    across two reports.
    """
    global _pending_action
    with _pending_lock:
        now = time.monotonic()
        superseded = (
            _pending_action is not None and now <= _pending_action["deadline"]
        )
        _pending_action = {
            "kind": kind,
            "files": sorted(files),
            "requester": _requester(source),
            "deadline": now + CONFIRM_TIMEOUT_SECONDS,
        }
    if superseded:
        source.reply(tr("command.action.superseded"))
    _reply_lines(source, lines)


def _take_pending(source: CommandSource) -> Optional[Dict[str, Any]]:
    """The staged action — checked, claimed and cleared in one step.

    Reading and emptying used to be two steps with a gap between them, and three things run
    through that gap: MCDR's command executor (which is a single thread, but a second
    ``confirm`` can queue behind the first), the interval scheduler, and the cleanup reminder,
    which stages a plan of its own. Within the gap the same plan could be handed out twice, so
    one ``!!muc confirm`` could run a whole batch download twice — twice the bandwidth for the
    same files — or report a deletion against a file another confirm had already removed.

    Taking the plan out of the slot first makes "this plan has been consumed" a fact instead of
    a race: whoever receives the dictionary is the only one who ever will. The three refusal
    paths still answer separately, because "you never staged anything", "yours expired" and
    "that was somebody else's" ask for three different next actions.

    The requester check puts the plan *back* when it was not theirs — their confirm is a
    mistake, not a decision, and the admin who staged it can still use it. Only into a free
    slot, though: if a new plan was staged in the meantime, clobbering it with the old one
    would be the opposite of what the two-step form is for.
    """
    global _pending_action
    with _pending_lock:
        pending, _pending_action = _pending_action, None
    if pending is None:
        source.reply(tr("command.action.nothing"))
        return None
    if time.monotonic() > pending["deadline"]:
        source.reply(tr("command.action.expired", seconds=CONFIRM_TIMEOUT_SECONDS))
        return None
    # 空字符串是「提醒替所有人准备的」——没有任何命令来源会产生它（见 _requester），
    # 所以它专门表示「读到这条的任一管理员都可以确认」。
    if pending["requester"] and pending["requester"] != _requester(source):
        with _pending_lock:
            if _pending_action is None:
                _pending_action = pending
        source.reply(tr("command.action.other_player", player=pending["requester"]))
        return None
    return pending


def _manual_download(source: CommandSource, handle: str, prefix: str) -> None:
    """``download <编号|Mod 名|all>`` — stage a fetch of one mod, or of every mod that needs one.

    Works with ``download.enabled`` off, which is the point: the automatic setting answers
    "fetch everything you find", and an admin who wants one mod now should not have to switch it
    on and wait for a whole run to pick it up.
    """
    report = _last_report
    if report is None:
        source.reply(tr("command.no_report_yet", command=_reply_command))
        return
    text = (handle or "").strip()
    if not text:
        source.reply(tr("command.download.usage", command=prefix))
        return
    if text.lower() == ALL_TARGET:
        _manual_download_all(source, prefix)
        return
    entry = _resolve_handle(source, report, text, prefix=prefix, action="download")
    if entry is None:
        return
    number = _number_of(report, entry)

    reason = _download_blocker(entry, prefix, number)
    if reason is not None:
        source.reply(reason)
        return

    _stage_action(
        "download", source, report, entry,
        [
            tr("command.download.plan_header", count=1),
            entry_line_text(entry, tr),
            tr("command.download.plan_file",
               file=safe_jar_name(entry.download_filename, entry.fallback_file_name()),
               size=_format_size(entry.download_size) if entry.download_size
               else tr("command.download.size_unknown")),
            _confirm_ask(prefix),
        ],
    )


def _download_all_candidates(report: Report) -> Tuple[List[UpdateEntry], List[UpdateEntry]]:
    """Split the pending updates into what can be fetched and what cannot.

    The second list is what keeps the plan honest. A project can publish a version whose files
    were all withdrawn, and the platform then hands us a version with nothing to fetch — the
    plan says how many were passed over instead of quietly listing fewer mods than the report
    shows. Both lists are returned rather than only the fetchable one so the caller can say so.
    """
    candidates: List[UpdateEntry] = []
    blocked: List[UpdateEntry] = []
    for entry in report.updates:
        if entry.download_url and entry.download_sha1:
            candidates.append(entry)
        else:
            blocked.append(entry)
    return candidates, blocked


def _manual_download_all(source: CommandSource, prefix: str) -> None:
    """``download all`` — stage one fetch covering every mod that has something to fetch."""
    report = _last_report
    if report is None:
        source.reply(tr("command.no_report_yet", command=_reply_command))
        return

    candidates, blocked = _download_all_candidates(report)
    if not candidates:
        source.reply(
            tr("command.download.all_no_files", count=len(blocked))
            if blocked
            else tr("command.download.all_none")
        )
        return

    known = sum(entry.download_size or 0 for entry in candidates)
    unknown = sum(1 for entry in candidates if not entry.download_size)
    lines = [
        tr("command.download.all_header_unknown", count=len(candidates), unknown=unknown)
        if unknown
        else tr("command.download.all_header", count=len(candidates),
                size=_format_size(known))
    ]
    for entry in candidates[:BULK_PLAN_ROWS]:
        lines.append(entry_line_text(entry, tr))
    if len(candidates) > BULK_PLAN_ROWS:
        lines.append(tr("report.and_more", count=len(candidates) - BULK_PLAN_ROWS, command=_reply_command))
    if blocked:
        lines.append(tr("command.download.all_skipped", count=len(blocked)))
    lines.append(_confirm_ask(prefix))

    _stage_batch("download_all", source, [entry.file_name for entry in candidates], lines)


def _download_blocker(entry: UpdateEntry, prefix: str, number: Optional[int]) -> Optional[str]:
    """Why this entry cannot be fetched, or ``None`` when it can.

    One message per situation rather than a single "cannot download", because the four cases
    ask for four different things from the admin — and the one that matters most is the second:
    a build that is already in the download folder needs ``install``, and telling its owner
    "cannot download" would send them looking for a problem that does not exist.
    """
    if entry.status == STATUS_AWAITING_INSTALL:
        return tr("command.download.already", name=entry.name,
                  command="{} install {}".format(prefix, number))
    if entry.status == STATUS_UPDATE_AVAILABLE:
        if not entry.download_url or not entry.download_sha1:
            return tr("command.download.no_file", name=entry.name)
        return None
    if entry.status == STATUS_NO_COMPATIBLE_BUILD:
        return tr("command.download.no_build", name=entry.name)
    if entry.status in (STATUS_UP_TO_DATE, STATUS_LOCAL_AHEAD):
        return tr("command.download.current", name=entry.name,
                  version=entry.local_version or "?")
    return tr("command.download.unresolvable", name=entry.name,
              status=tr("status." + entry.status))


def _manual_install(source: CommandSource, handle: str, prefix: str) -> None:
    """``install <编号|Mod 名|all>`` — authorise downloaded builds for the next stop.

    The build has to be on disk already: fetching is ``!!muc download``'s job, and letting this
    command imply it would make the two-step form ambiguous about what is being confirmed.
    """
    report = _last_report
    if report is None:
        source.reply(tr("command.no_report_yet", command=_reply_command))
        return
    text = (handle or "").strip()
    if not text:
        source.reply(tr("command.install.usage", command=prefix))
        return
    if text.lower() == ALL_TARGET:
        _manual_install_all(source, prefix)
        return
    entry = _resolve_handle(source, report, text, prefix=prefix, action="install")
    if entry is None:
        return
    number = _number_of(report, entry)

    if entry.status != STATUS_AWAITING_INSTALL:
        source.reply(
            tr("command.install.not_downloaded", name=entry.name,
               command="{} download {}".format(prefix, number))
            if entry.status == STATUS_UPDATE_AVAILABLE
            else tr("command.install.not_applicable", name=entry.name,
                    status=tr("status." + entry.status))
        )
        return

    upstream = entry.download_filename or entry.fallback_file_name()
    lines = [
        tr("command.install.plan_header"),
        tr("command.install.plan_swap", old=entry.file_name,
           new=safe_jar_name(upstream, entry.fallback_file_name())),
    ]
    if _config.download.install_on_stop:
        # Said out loud rather than silently accepted: on a server that installs everything
        # anyway this command changes nothing, and an admin who did not know that would think
        # they had just narrowed the next stop to one mod.
        lines.append(tr("command.install.plan_already_automatic"))
    lines.append(_confirm_ask(prefix))
    _stage_action("install", source, report, entry, lines)


def _manual_install_all(source: CommandSource, prefix: str) -> None:
    """``install all`` — stage the authorisation of every downloaded build."""
    report = _last_report
    if report is None:
        source.reply(tr("command.no_report_yet", command=_reply_command))
        return

    pending = report.awaiting_install
    if not pending:
        source.reply(tr("command.install.all_none"))
        return

    lines = [tr("command.install.all_header", count=len(pending))]
    for entry in pending[:BULK_PLAN_ROWS]:
        lines.append(tr("command.install.plan_swap", old=entry.file_name,
                        new=safe_jar_name(entry.download_filename,
                                          entry.fallback_file_name())))
    if len(pending) > BULK_PLAN_ROWS:
        lines.append(tr("report.and_more", count=len(pending) - BULK_PLAN_ROWS, command=_reply_command))
    if _config.download.install_on_stop:
        lines.append(tr("command.install.plan_already_automatic"))
    lines.append(_confirm_ask(prefix))

    _stage_batch("install_all", source, [entry.file_name for entry in pending], lines)


def _manual_confirm(source: CommandSource, prefix: str) -> None:
    """``confirm`` — carry out whatever ``download`` / ``install`` / ``delete`` staged.

    Taking the plan out of the slot (see :func:`_take_pending`) *is* the consumption: nothing
    below this line clears anything, because there is nothing left to clear, and every path that
    returns early has already spent the plan it refused. The exception is the reminder's plan,
    which is put back untouched when the confirm was not its owner's.
    """
    pending = _take_pending(source)
    if pending is None:
        return

    if pending["kind"] in _DELETE_KINDS and not _deletion_allowed():
        # The option was switched off between the two commands (``reload`` does not touch the
        # slot). The plan has lost the thing that authorised it, so it is dropped rather than
        # carried out — a gate on the command but not here would let a staged plan walk past
        # the switch, which is the one thing it exists to stop.
        _refuse_deletion(source, prefix)
        return

    if pending["kind"] in _BULK_DELETE_KINDS:
        # 直接从磁盘重新推导集合，而不是从报告里挑：这个命令删的是文件，报告只是快照。
        _confirm_cleanup(source, pending, prefix)
        return
    if pending["kind"] in ("download_all", "install_all"):
        _confirm_batch(source, pending, prefix)
        return

    report = _last_report
    entry = report.entry_by_handle(str(pending["number"])) if report is not None else None
    if entry is None or entry.file_name != pending["file_name"]:
        # The report was replaced between the two commands, so the number means something else
        # now — act on nothing rather than on whatever it happens to point at.
        source.reply(tr("command.action.stale", command=prefix))
        return

    number = int(pending["number"] or 0)
    if pending["kind"] == "download":
        _confirmed_download(source, entry, number, prefix)
    elif pending["kind"] == "delete":
        _confirmed_delete(source, entry)
    else:
        _confirmed_install(source, entry, prefix)


def _confirm_batch(source: CommandSource, pending: Dict[str, Any], prefix: str) -> None:
    """Carry out a staged bulk action, after re-deriving it from the current report.

    The *set* is compared rather than a single handle, because "these mods" is what the admin
    approved. Comparing a count would not do either: two swapped entries keep the count and
    change the work. Anything other than an exact match is dropped whole — running the
    intersection and reporting success would leave part of the batch silently undone, which is
    worse than asking for the command again. The plan was taken out of the slot by the caller
    before this ran, so dropping it needs no second step.
    """
    kind = pending["kind"]
    report = _last_report
    if kind == "download_all":
        entries: List[UpdateEntry] = (
            _download_all_candidates(report)[0] if report is not None else []
        )
    else:
        entries = list(report.awaiting_install) if report is not None else []

    if sorted(entry.file_name for entry in entries) != pending["files"]:
        source.reply(tr("command.action.stale_batch",
                        command="{} {}".format(prefix, kind.split("_", 1)[0])))
        return

    if kind == "download_all":
        _confirmed_download_all(source, entries, prefix)
    else:
        _confirmed_install_all(source, entries, prefix)


def _confirmed_download_all(
    source: CommandSource, entries: Sequence[UpdateEntry], prefix: str
) -> None:
    """Run the batch fetch on its own thread, for the same reason the single form does.

    One transfer at a time inside that thread: the downloader is sequential by design, and a
    batch is exactly the case where twenty parallel connections would be a worse neighbour.

    A batch takes the same claims the single form does, and it did not use to. The comment on
    :data:`_inflight_downloads` says why the claims exist — a second download of one build opens
    a second connection for the same bytes and fights its own ledger record — and ``download all``
    was the one path that took none, so two batches, or a batch plus ``download <number>``,
    wrote the same temporary file at once. Measured on Windows before this changed: one of the
    two transfers failed with ``could not put the file in place: [WinError 32]`` while the file
    itself was fine, so the batch summary said ``failed=1`` about a build that was on disk.
    """
    claimed, busy = _begin_batch_download(entries)
    if not claimed:
        _reply_to(source, tr("command.download.batch_all_in_flight",
                             names=", ".join(entry.name for entry in busy[:5])))
        return
    if busy:
        _reply_to(source, tr("command.download.batch_in_flight", count=len(busy),
                             names=", ".join(entry.name for entry in busy[:5])))

    source.reply(tr("command.download.batch_started", count=len(claimed)))

    def run() -> None:
        try:
            outcomes = _perform_manual_downloads(claimed)
        except Exception as error:  # noqa: BLE001 - a failure must not take the server down
            server = _server
            if server is not None:
                server.logger.exception("batch download failed")
            _reply_to(source, tr("command.download.batch_failed", reason="{}: {}".format(
                type(error).__name__, error)))
            return
        finally:
            # Released whatever happened, and before the outcome is reported, so a retry is
            # possible the moment the reader is told it failed.
            _release_batch_download(claimed)
        if outcomes is None:
            _reply_to(source, tr("command.download.batch_failed",
                                 reason=tr("command.download.bad_folder")))
            return

        server = _server
        if server is not None and _last_report is not None:
            folder, _reason = resolve_download_folder(server, _config)
            if folder is not None:
                # The same lines the automatic pass prints, so a batch started by hand leaves
                # the same trace in the console as one the schedule started.
                _log_download_outcomes(server, _last_report, outcomes, folder)

        counts = _download_tally(outcomes)
        _reply_to(source, tr("command.download.batch_done",
                             downloaded=counts[STATUS_DOWNLOADED],
                             existing=counts[STATUS_ALREADY_PRESENT],
                             failed=counts[STATUS_FAILED],
                             skipped=counts[STATUS_SKIPPED]))
        failed = [outcome.name for outcome in outcomes if outcome.status == STATUS_FAILED]
        if failed:
            _reply_to(source, tr("command.download.batch_failed_names",
                                 names=", ".join(failed[:5])))
        if counts[STATUS_DOWNLOADED] or counts[STATUS_ALREADY_PRESENT]:
            _reply_to(source, tr("command.download.batch_hint",
                                 command="{} install all".format(prefix)))

    threading.Thread(
        target=run, name="mod_update_checker_batch_download", daemon=True
    ).start()


def _begin_download(file_name: str) -> bool:
    """Claim ``file_name`` for one transfer, or report that somebody else holds it.

    Claimed on the *command* thread, before the reply, so "started" and "already running" are
    decided once and decide the sentence the admin gets — rather than a message that depends on
    which of two threads happened to win a race a moment later.
    """
    with _inflight_lock:
        if file_name in _inflight_downloads:
            return False
        _inflight_downloads.add(file_name)
        return True


def _end_download(file_name: str) -> None:
    """Release a claim taken by :func:`_begin_download`, whatever happened to the transfer."""
    with _inflight_lock:
        _inflight_downloads.discard(file_name)


def _begin_batch_download(
    entries: Sequence[UpdateEntry],
) -> Tuple[List[UpdateEntry], List[UpdateEntry]]:
    """Claim every entry in ``entries`` that nobody holds. ``(claimed, busy)``.

    Taken in one pass under the lock rather than one entry at a time, because a batch is a unit:
    deciding per entry would let a second batch interleave with this one and each end up with
    half of the set. ``busy`` is returned rather than dropped, because "which of them" is what
    makes the message useful — a bare "some of that was already running" leaves the admin to
    guess.
    """
    claimed: List[UpdateEntry] = []
    busy: List[UpdateEntry] = []
    with _inflight_lock:
        for entry in entries:
            if entry.file_name in _inflight_downloads:
                busy.append(entry)
                continue
            _inflight_downloads.add(entry.file_name)
            claimed.append(entry)
    return claimed, busy


def _release_batch_download(entries: Sequence[UpdateEntry]) -> None:
    """Release claims taken by :func:`_begin_batch_download`."""
    with _inflight_lock:
        for entry in entries:
            _inflight_downloads.discard(entry.file_name)


def _confirmed_download(
    source: CommandSource, entry: UpdateEntry, number: int, prefix: str
) -> None:
    """Run the fetch the plan was about, on its own thread.

    Off MCDR's command thread because it is a multi-megabyte transfer: replying first and
    fetching behind is what keeps the server's own command handling responsive. Nothing needs a
    lock between two downloads of *different* mods, and the ledger is saved per file.

    The same mod twice is a different matter, and that is what the claim below is for: two
    admins, or one admin pressing enter twice, would otherwise open two connections for the same
    bytes and race each other's ledger record. The second one is told so instead of being
    silently served a second copy of the same work.
    """
    if not _begin_download(entry.file_name):
        source.reply(tr("command.download.in_flight", name=entry.name))
        return

    source.reply(tr("command.download.started", name=entry.name,
                    version=entry.latest_version or "?"))

    def run() -> None:
        try:
            outcome = _perform_manual_download(entry)
        except Exception as error:  # noqa: BLE001 - a failure must not take the server down
            server = _server
            if server is not None:
                server.logger.exception("manual download failed")
            _reply_to(source, tr("command.download.failed", name=entry.name,
                                 reason="{}: {}".format(type(error).__name__, error)))
            return
        finally:
            # Released as soon as the transfer is over, before the outcome is reported: a retry
            # of the same mod should be possible the moment the reader is told it failed.
            _end_download(entry.file_name)
        if outcome is None:
            _reply_to(source, tr("command.download.failed", name=entry.name,
                                 reason=tr("command.download.bad_folder")))
        elif outcome.status in (STATUS_DOWNLOADED, STATUS_ALREADY_PRESENT):
            _reply_to(source, tr("command.download.done", name=entry.name,
                                 version=entry.latest_version or "?",
                                 path=outcome.path,
                                 command="{} install {}".format(prefix, number)))
        else:
            _reply_to(source, tr("command.download.failed", name=entry.name,
                                 reason=_reason_text("download.reason.", outcome.detail)))

    threading.Thread(
        target=run, name="mod_update_checker_manual_download", daemon=True
    ).start()


def _perform_manual_downloads(
    entries: Sequence[UpdateEntry],
) -> Optional[List[DownloadOutcome]]:
    """Fetch these entries, outside the check run. ``None`` when the folder is unusable.

    One function for the single and the bulk form, because the mechanics — the size limit, the
    retry budget, the ledger, the folder — must not be able to disagree between two commands
    that differ only in how many mods they were pointed at.
    """
    server = _server
    assert server is not None
    folder, _reason = resolve_download_folder(server, _config)
    if folder is None:
        return None

    options = DownloadOptions(
        folder=folder,
        max_bytes=max(1, int(_config.download.max_size_mb)) * 1024 * 1024,
        retries=max(0, int(_config.download.retries)),
    )
    ledger = DownloadLedger(
        Path(server.get_data_folder()) / DOWNLOAD_LEDGER_FILE_NAME, logger=server.logger
    )
    http = _make_http_client(_config)
    try:
        wanted = list(entries)
        outcomes = Downloader(http, options, logger=server.logger, ledger=ledger).run(wanted)
        # The builds are verified on disk now, so promote them directly without re-hashing.
        _mark_ready_from_outcomes(wanted, outcomes)
        if _last_report is not None:
            _last_report.download_folder = str(folder)
    finally:
        http.close()
        ledger.save()
    return outcomes


def _perform_manual_download(entry: UpdateEntry) -> Optional[DownloadOutcome]:
    """The single-mod form, kept as its own seam so a test can stand in for one fetch."""
    outcomes = _perform_manual_downloads([entry])
    if outcomes is None:
        return None
    for outcome in outcomes:
        if outcome.file_name == entry.file_name:
            return outcome
    return None


def _confirmed_install(
    source: CommandSource, entry: UpdateEntry, prefix: str
) -> None:
    """Mark one downloaded build as authorised, for the next ``on_server_stop``.

    Nothing is copied here. The install only ever happens with the server down, so this writes
    a mark on the ledger record and says when it will be acted on — which is also why it needs
    a confirmation: the admin is approving an action they will not be present for.
    """
    server = _server
    assert server is not None
    ledger = DownloadLedger(
        Path(server.get_data_folder()) / DOWNLOAD_LEDGER_FILE_NAME, logger=server.logger
    )
    if not ledger.approve(entry_key(entry)):
        # The record is written when the file lands, so this means the download folder was
        # emptied or the ledger edited by hand behind the plugin's back.
        source.reply(tr("command.install.no_record", name=entry.name))
        return
    ledger.save()
    source.reply(tr("command.install.approved", name=entry.name,
                    version=entry.latest_version or "?",
                    command="{} status".format(prefix)))


def _confirmed_install_all(
    source: CommandSource, entries: Sequence[UpdateEntry], prefix: str
) -> None:
    """Authorise a whole batch — one ledger record at a time.

    Records rather than a flag flipped over the ledger, for the same reason the single form
    refuses to widen into the whole set: the ledger is also the work list the *next stop* will
    read, so marking all of it would authorise builds this command was never about — including
    ones fetched on a day the admin has forgotten about. A record that cannot be found is
    reported rather than created, because approving a file that nothing on disk claims would
    authorise an install that may have nothing to install.
    """
    server = _server
    assert server is not None
    ledger = DownloadLedger(
        Path(server.get_data_folder()) / DOWNLOAD_LEDGER_FILE_NAME, logger=server.logger
    )
    approved: List[UpdateEntry] = []
    missing: List[UpdateEntry] = []
    for entry in entries:
        (approved if ledger.approve(entry_key(entry)) else missing).append(entry)
    ledger.save()

    if approved:
        source.reply(tr("command.install.all_approved", count=len(approved),
                        command="{} status".format(prefix)))
    if missing:
        source.reply(tr("command.install.all_missing", count=len(missing),
                        names=", ".join(entry.name for entry in missing[:5])))


def _reply_to(source: CommandSource, message: str) -> None:
    """Reply to a command source from a background thread, tolerating a vanished player."""
    try:
        source.reply(message)
    except Exception as error:  # noqa: BLE001 - the player may have left mid-download
        server = _server
        if server is not None:
            server.logger.debug("could not reply to {}: {}".format(source, error))


def _approved_install_count(server: PluginServerInterface) -> int:
    """How many downloads an admin has authorised by hand.

    Read for the status page only. ``!!muc status`` reports the automatic setting, and after
    ``!!muc install`` that one line would otherwise still say "off" — technically true, and
    exactly the kind of half-answer that makes an admin go looking for a change that is already
    there.
    """
    ledger = DownloadLedger(
        Path(server.get_data_folder()) / DOWNLOAD_LEDGER_FILE_NAME, logger=None
    )
    return len(ledger.approved_keys())


def _manual_map_state(server: PluginServerInterface) -> str:
    """One line for the status page: is the mapping file loaded, and with how much in it?

    Worth a line because the file is silent by design — it changes no setting and prints
    nothing while it works. Without this, "I wrote that file and nothing happened" has no way
    to be answered other than by reading the config and guessing.
    """
    configured = str(_config.sources.manual_map or "").strip()
    if not configured:
        return tr("command.status.manual_map_off")

    try:
        base = Path(server.get_data_folder())
    except Exception as error:  # noqa: BLE001 - a status page is not worth failing over
        return tr(
            "command.status.manual_map_broken",
            detail="{}: {}".format(type(error).__name__, error),
        )

    path, _reason = resolve_map_file(base, configured)
    if path is None:
        return tr("command.status.manual_map_invalid", value=configured)

    mapping = ProjectMap(path)
    if mapping.error:
        return tr("command.status.manual_map_broken", detail=mapping.error)
    if not mapping.loaded:
        return tr("command.status.manual_map_empty", name=path.name)
    return tr(
        "command.status.manual_map",
        name=path.name,
        hashes=mapping.hashes,
        ids=mapping.mod_ids,
    )


def _backup_state(directory: Any) -> str:
    """The ``旧版备份`` line: how many, how big, how many are past the threshold.

    Counted from the directory rather than from the last report, so the line is true on a
    server that has not run a check since the last install — which is exactly the server whose
    backups the admin is asking about.
    """
    backups = list_backups(directory)
    if not backups:
        return tr("command.status.backup_none")
    days = max(0, int(_config.cleanup.max_age_days))
    expired_count = len(expired(backups, days))
    value = tr("command.status.backup", count=len(backups),
               size=_format_size(total_bytes(backups)))
    if expired_count:
        value += tr("command.status.backup_expired", count=expired_count, days=days)
        # Only when there is something to delete: on a server with nothing expired, "deletion is
        # off" is not a fact anyone needs, and printing it on every status screen would turn a
        # safety switch into wallpaper. When there is something, it is the answer to the
        # question the line just raised — why nothing has offered to clean these up.
        if not _deletion_allowed():
            value += tr("command.status.backup_locked")
    return value


def _status_screen(
    server: PluginServerInterface,
    config: Config,
    report: Optional[Report],
    scan: Any,
    context: Any,
) -> RTextList:
    """The whole status screen, from what has already been read. Draws nothing, reads nothing.

    Split out of :func:`_show_status` so that everything the screen says can be tested without
    a thread, a server or a mods folder: every fact it prints arrives as an argument, and the
    only module state it touches is through functions that take the server (the config path, the
    ledger count, the map file). That is also what makes it the second half of the two-stage
    command — the stage that has no business on MCDR's command thread is the *scan*.

    One rich message rather than a line per ``reply`` call: the lines are a single screen, and
    building them as one ``RTextList`` is what lets colours and the title bar survive. (A
    ``server.logger`` call cannot do this — MCDR's log formatter stringifies its argument and
    ``RTextBase.__str__`` drops the colour, which is why the console paths log plain strings.)
    """
    modrinth_state = (
        tr("command.status.enabled") if config.sources.modrinth.enabled
        else tr("command.status.disabled")
    )
    automatic = config.download.install_on_stop
    if automatic:
        install_state, install_colour = tr("command.status.install_on"), RColor.yellow
    else:
        approved = _approved_install_count(server)
        install_state = (
            tr("command.status.install_pending", count=approved) if approved
            else tr("command.status.install_off")
        )
        install_colour = RColor.yellow if approved else RColor.gray
    parts = RTextList(
        _title_line(server),
        "\n",
        _field(
            tr("command.status.server_label"),
            tr("command.status.server", version=context.mc_version or "?",
               loader=context.loader, source=context.mc_version_source),
            RColor.white,
        ),
    )
    # 版本识别的降级说明：``server.get_server_information()`` 拿不到版本时（停服、老 MCDR），
    # 版本是从日志或 Mod 元数据推出来的——那远不如服务端自己报的可靠，后果是所有 Mod 都可能被
    # 判成「无适配构建」。这一行只在真的降级时出现，并把「怎么修」一起说了。
    if context.mc_version and context.mc_version_source in ("log", "mods"):
        parts.append("\n")
        parts.append(
            _field(
                tr("command.status.version_guess_label"),
                tr("command.status.version_guess", source=context.mc_version_source),
                RColor.yellow,
            )
        )
    parts.append("\n")
    # A folder that could not be listed and a folder with no jars in it both report a count of
    # zero, and only one of them is something the admin has to fix. Say which one this is.
    unreadable = getattr(scan, "directory_error", "")
    parts.append(
        _field(
            tr("command.status.mods_dir_label"),
            tr("command.status.mods_unreadable", directory=scan.directory, error=unreadable)
            if unreadable
            else tr("command.status.mods_dir", directory=scan.directory, count=len(scan.mods)),
            RColor.yellow if unreadable else RColor.white,
        )
    )
    parts.append(
        # The file the rest of this page was read from. Nothing else in the plugin ever shows
        # it, and "which file is this server actually using" is otherwise unanswerable from
        # the player's side of the server — the question that made a config file somebody had
        # edited and an install the plugin had done look like two different things.
        "\n"
    )
    parts.append(
        _field(
            tr("command.status.config_label"),
            tr("command.status.config", path=_config_path(server)),
            RColor.white,
        )
    )
    parts.append("\n")
    parts.append(
        _field(tr("command.status.upstream_label"),
               tr("command.status.upstream", modrinth=modrinth_state),
               RColor.white)
    )
    parts.append("\n")
    parts.append(
        _field(
            tr("command.status.manual_map_label"),
            _manual_map_state(server),
            RColor.white,
        )
    )
    # The setting that changes files on this server belongs on the page that describes
    # what the plugin is doing, not only in the config file.
    parts.append("\n")
    parts.append(
        _field(
            tr("command.status.install_label"),
            install_state,
            install_colour,
        )
    )
    # 备份这一类东西以前完全没有出现在任何界面上：管理员装了半年插件，mods/ 里堆着多少
    # 个 .old 只有他自己 ls 才知道。这一行是它在状态屏上的位置，list 里则是完整的行。
    parts.append("\n")
    parts.append(
        _field(
            tr("command.status.backup_label"),
            _backup_state(scan.directory),
            RColor.white,
        )
    )
    if config.check.ignored_mods:
        parts.append("\n")
        parts.append(
            _field(
                tr("command.status.ignored_label"),
                tr("command.status.ignored", count=len(config.check.ignored_mods),
                   names=", ".join(config.check.ignored_mods[:8])),
                RColor.white,
            )
        )
    parts.append("\n")
    if report is None:
        parts.append(_field(tr("command.status.last_report_label"),
                            tr("command.status.never_checked"), RColor.gray))
    else:
        parts.append(
            _field(
                tr("command.status.last_report_label"),
                tr("command.status.last_report", when=report.generated_at,
                   actionable=report.actionable_count),
                RColor.white,
            )
        )
    parts.append("\n")
    parts.append(
        _field(
            tr("command.status.scheduling_label"),
            tr("command.status.scheduling",
               on_start=tr("command.status.yes") if config.check.on_server_start
               else tr("command.status.no"),
               hours=config.check.interval_hours),
            RColor.white,
        )
    )
    # 这一屏没有可点可悬的东西，底栏就是一条闭合线——它把这块输出和后面别的输出分开。
    parts.append("\n")
    parts.append(_rule_line())
    return parts


def _status_worker(source: CommandSource) -> None:
    """Scan and reply — the half of ``!!muc status`` that must not run on the command thread.

    The scan is deliberately made with ``hashes=False``: this page shows a jar count, a
    directory and a detected version, and it has no use for a SHA-1 — computing one per jar
    would mean reading every jar's bytes rather than its central directory. That switch is not
    permission to do the reading *here*, though: ``scan_mods`` still opens every archive, and
    MCDR runs every command callback on its one ``SyncTaskExecutor`` thread — the same thread
    that dispatches every plugin event and every ``!!MCDR`` command. MCDR's watchdog starts
    complaining (and rebuilding the executor) when that thread stops answering, and on a real
    modpack this page is a second of reading for a screen that only wants a count.

    The reply goes out from here on the normal ``source.reply`` path, which is the same path the
    check command replies on and is safe from any thread (MCDR's own ``tell`` / console print
    both are). What stays on the command thread is the acknowledgement, so a reader is never
    left with silence wondering whether the command registered.
    """
    try:
        server = _server
        if server is None:
            return
        config = _config
        report = _last_report
        try:
            scan, context = _scan_current(server, config, hashes=False)
        except Exception as error:  # noqa: BLE001 - a status page is not worth a traceback
            server.logger.warning(
                "could not read the server state for the status page: {}: {}".format(
                    type(error).__name__, error
                )
            )
            source.reply(tr("command.status_failed",
                            error="{}: {}".format(type(error).__name__, error)))
            return
        source.reply(_status_screen(server, config, report, scan, context))
    finally:
        _status_lock.release()


def _show_status(source: CommandSource) -> Optional[threading.Thread]:
    """``!!muc status`` — reply that the page is being built, then build it off-thread.

    The shape of ``_trigger_check``: the acknowledgement is the command thread's whole job, and
    everything that touches a disk belongs to the thread below. What made this different from
    the check is that the answer is a *screen*, so the reading and the drawing are split —
    :func:`_status_screen` takes everything it needs as arguments and can be rendered head-less.

    Re-entry is refused rather than queued: two quick invocations would both read the whole
    ``mods/`` folder to produce the same screen, and the second one is always a double tap.

    Returns the worker thread, which is only for the tests to join; MCDR ignores a command
    callback's return value.
    """
    server = _server
    if server is None:
        return None
    if not _status_lock.acquire(blocking=False):
        source.reply(tr("command.status_already_running"))
        return None
    source.reply(tr("command.status_started"))
    thread = threading.Thread(
        target=_status_worker, args=(source,), name="mod_update_checker_status", daemon=True
    )
    thread.start()
    return thread


def _reload_config(source: CommandSource) -> None:
    server = _server
    if server is None:
        return
    global _config
    _config = _load_config(server)
    # A plan is shown with the settings that were in force when it was staged — the size limit,
    # the retry count, the folder. Re-reading the config can change all three, so the plan is
    # dropped rather than carried out against numbers the admin never saw.
    _clear_pending()
    _stop_scheduler()
    _start_interval_scheduler(server)
    source.reply(tr("console.config_reloaded"))


def _rule_line(caption: str = "") -> RTextList:
    return _screens_rule_line(caption, _server)


def _rows_rule_hint() -> str:
    return _screens_rows_rule_hint(tr)


def _list_filter_hover() -> str:
    return _screens_list_filter_hover(tr)


def _show_help(source: CommandSource, prefix: str = ROOT_LITERALS[0]) -> None:
    """The landing page: what this plugin's commands are, and what each one does.

    Also what the bare command shows — ``!!muc`` with nothing after it. That is the convention
    this project follows for every plugin: a bare invocation teaches the syntax instead of
    guessing what the reader wanted, because a reader who typed no arguments is far more likely
    to be looking for the command list than for a particular one of them.

    ``prefix`` is the spelling actually typed, so ``!!muc help`` lists ``!!muc ...`` and not
    the other alias. The other spelling is mentioned once in the usage line instead.

    Every row is clickable. ``list``, ``check``, ``confirm`` and friends run when clicked —
    they work bare, and running them is what the reader wants. The four whose useful form takes
    an argument (``info``, ``download``, ``install``) suggest instead, filling the input box
    ready for one rather than firing a command that can only answer with its own usage.
    """
    other = next((name for name in ROOT_LITERALS if name != prefix), prefix)
    # Built with explicit ``tr`` calls rather than by looping over a tuple of keys: the
    # catalogue invariant collects key literals from their call sites, so a key reached through
    # a variable would look unused and be reported as a stale entry.
    #
    # Each row is ``(description, command, action, hover)``: the description is the short line
    # the reader scans, and everything that would have been a parenthetical — what the argument
    # accepts, what the step does — moved into the hover. The page is a table of contents; the
    # footnotes belong on the entries.
    entries = (
        (tr("command.help.entry_check"), prefix + " check", RAction.run_command,
         tr("command.help.hover_check")),
        (tr("command.help.entry_list"), prefix + " list", RAction.run_command,
         _list_filter_hover()),
        (tr("command.help.entry_summary"), prefix + " summary", RAction.run_command,
         tr("command.help.hover_summary")),
        (tr("command.help.entry_info"), prefix + " info", RAction.suggest_command,
         tr("command.help.hover_info")),
        (tr("command.help.entry_download"), prefix + " download", RAction.suggest_command,
         tr("command.help.hover_download")),
        (tr("command.help.entry_install"), prefix + " install", RAction.suggest_command,
         tr("command.help.hover_install")),
        (tr("command.help.entry_delete"), prefix + " delete", RAction.suggest_command,
         tr("command.help.hover_delete")),
        (tr("command.help.entry_cleanup"), prefix + " cleanup", RAction.run_command,
         tr("command.help.hover_cleanup")),
        (tr("command.help.entry_confirm"), prefix + " confirm", RAction.run_command,
         tr("command.help.hover_confirm")),
        (tr("command.help.entry_status"), prefix + " status", RAction.run_command,
         tr("command.help.hover_status")),
        (tr("command.help.entry_reload"), prefix + " reload", RAction.run_command,
         tr("command.help.hover_reload")),
        (tr("command.help.entry_help"), prefix + " help", RAction.run_command,
         tr("command.help.hover_help")),
    )
    # The console is a fixed-width font, so character count is the width there; the game's
    # font is proportional, so the width comes from the model above. Same rows either way.
    is_player = getattr(source, "is_player", False)
    monospaced = not is_player
    if monospaced:
        width = max(len(command) for _description, command, _action, _hover in entries)
    else:
        width = max(text_quarters(command)
                    for _description, command, _action, _hover in entries)

    rows = RTextList()
    rows.append(_title_line(_server))
    rows.append("\n")
    rows.append(RText(tr("command.help.usage", command=prefix, alias=other), RColor.gray))
    rows.append("\n")
    rows.append(RText(tr("command.help.permission", level=_config.command_permission_level),
                      RColor.yellow))
    for description, command, action, hover in entries:
        rows.append("\n")
        rows.append(_help_line(description, command, action, width, monospaced, hover))
    rows.append("\n")
    rows.append(_rule_line(tr("command.rule.hint_help") if is_player else ""))
    source.reply(rows)


def _trigger_check(source: CommandSource) -> None:
    source.reply(tr("command.check_started"))
    threading.Thread(
        target=lambda: _run_check(_server, source=source),  # type: ignore[arg-type]
        name="mod_update_checker_manual",
        daemon=True,
    ).start()


# --------------------------------------------------------------------------------------
# The command tree and its completions
# --------------------------------------------------------------------------------------


def _suggest_handles(pick: Any, include_all: bool = False) -> Any:
    """A completion provider for a command that takes a mod handle.

    Used by the MCDR **console**, which is the one place a ``!!`` command can be tab-completed:
    in game these are chat messages, and vanilla completes only its own ``/`` commands — no
    MCDR plugin can put suggestions into the chat box. So this is where "type half and press
    Tab" actually works; in game the equivalent is typing half and pressing enter, which
    :meth:`Report.resolve_handle` supports by accepting a unique prefix.

    ``pick`` decides which entries are worth offering per command: a download can only fetch
    what is waiting to be fetched, so suggesting the whole report would offer names that can
    only come back with an error. Handles are offered by **display name**, the spelling the
    listing shows, because that is the one a reader would have typed.
    """

    def provider(*_args: Any) -> List[str]:
        report = _last_report
        if report is None:
            return []
        entries = pick(report)
        names = [entry.name for entry in entries if entry.name]
        if include_all:
            names.insert(0, ALL_TARGET)
        return names

    return provider


def _command_tree(prefix: str):
    """The whole command tree for one root literal.

    Built per prefix rather than from ``Literal(ROOT_LITERALS)``. Both work — ``Literal`` has
    accepted ``str or Iterable[str]`` since before 2.13 (only its type annotation says
    otherwise) — but one tree per alias keeps the help message and the registered command
    trivially in step, and makes a failure on one alias distinguishable from the other.
    """
    return (
        Literal(prefix)
        .requires(lambda source, _prefix=prefix: _permit(source, _prefix), _denied)
        # Bare command = the help page, by project convention: an invocation with no arguments
        # is a reader asking what the commands are. The summary moved to its own word when this
        # changed — it is still one keystroke away, and it is no longer what an explorer gets.
        .runs(lambda source: _show_help(source, prefix))
        .then(
            Literal("help").runs(
                lambda source: _show_help(source, prefix)
            )
        )
        .then(Literal("summary").runs(lambda source: _show_summary(source, prefix)))
        .then(Literal("check").runs(_trigger_check))
        .then(
            Literal("list")
            .runs(lambda source: _show_list(source, "", prefix))
            .then(
                GreedyText("status").suggests(
                    lambda *_args: list(ALL_STATUSES)
                ).runs(
                    lambda source, context: _show_list(source, context["status"], prefix)
                )
            )
        )
        .then(
            Literal("info")
            .runs(lambda source: source.reply(tr("command.info.usage", command=_reply_command)))
            .then(
                GreedyText("target").suggests(
                    _suggest_handles(lambda report: report.entries)
                ).runs(
                    lambda source, context: _show_info(source, context["target"], prefix)
                )
            )
        )
        .then(Literal("status").runs(_show_status))
        .then(Literal("reload").runs(_reload_config))
        .then(
            Literal("download")
            .runs(lambda source: source.reply(tr("command.download.usage", command=prefix)))
            .then(
                GreedyText("target").suggests(
                    _suggest_handles(
                        lambda report: _download_all_candidates(report)[0], include_all=True
                    )
                ).runs(
                    lambda source, context: _manual_download(source, context["target"], prefix)
                )
            )
        )
        .then(
            Literal("install")
            .runs(lambda source: source.reply(tr("command.install.usage", command=prefix)))
            .then(
                GreedyText("target").suggests(
                    _suggest_handles(
                        lambda report: list(report.awaiting_install), include_all=True
                    )
                ).runs(
                    lambda source, context: _manual_install(source, context["target"], prefix)
                )
            )
        )
        .then(
            Literal("delete")
            # 裸 delete 给用法，和 info / download / install 一致：只说 "delete" 没说删什么，
            # 唯一能确定的事就是他还需要知道语法。
            .runs(lambda source: source.reply(tr("command.delete.usage",
                                                 command=prefix,
                                                 cleanup="{} cleanup".format(prefix))))
            .then(
                GreedyText("target").suggests(
                    _suggest_handles(lambda report: report.backups, include_all=True)
                ).runs(
                    lambda source, context: _manual_delete(source, context["target"], prefix)
                )
            )
        )
        .then(Literal("cleanup").runs(lambda source: _manual_cleanup(source, prefix)))
        .then(Literal("confirm").runs(lambda source: _manual_confirm(source, prefix)))
    )


def _register_commands(server: PluginServerInterface) -> None:
    """Register the command tree and the ``!!help`` line, once, at load.

    The help entry's permission is **0**, not ``command_permission_level``, and that is the fix
    for a mismatch MCDR's design creates: a help message carries its permission as a *value*
    (``HelpMessage.permission``) and MCDR filters on that value when ``!!help`` is rendered, so
    an entry keeps the level it was registered with while the command gate below reads the config
    every time it runs. Switching the level and then ``!!muc reload`` therefore left the command
    working and ``!!help`` either silent about it (level 3 -> 0) or advertising an entry nobody
    could click (0 -> 3).

    Registering at 0 and stating the required level **in the text** removes the whole class:
    there is nothing left to refresh, so nothing to get wrong on reload, and the entry cannot
    become a lie. The alternative — re-registering help on every config reload — was rejected
    because MCDR *appends* help messages, so a second registration with the same prefix shows the
    line twice rather than replacing it.
    """
    for prefix in ROOT_LITERALS:
        server.register_help_message(
            prefix,
            tr("help.modupdate", level=_config.command_permission_level),
            permission=0,
        )
        server.register_command(_command_tree(prefix))


# --------------------------------------------------------------------------------------
# MCDR lifecycle
#
# These are plain module-level functions named after the events, which is MCDR's documented
# convention: it discovers them by name on the entry module and registers them itself.
#
# They must NOT also be passed to ``server.register_event_listener``. During plugin loading
# that call is only *staged*, and it is then registered alongside the by-name discovery — so
# doing both registers every handler twice and fires each event twice. (The staging is why it
# looks harmless: no error, no warning, just a doubled post-startup check.)
# --------------------------------------------------------------------------------------


def on_load(server: PluginServerInterface, prev_module: Any) -> None:
    global _config, _last_report, _last_server_running, _server, _online_players

    _server = server

    # A reload constructs a fresh module and hands the old one over here. Two things have to
    # be carried across, and one has to be *stopped*:
    #
    #   * the last report, because the admin is probably looking at it;
    #   * which players are online, because join/leave events are not replayed;
    #   * the previous module's scheduler thread, because it would otherwise keep firing checks
    #     against this server forever, once more on every reload. ``on_unload`` does run on a
    #     reload — MCDR's ``__reload_ready_plugins`` calls ``__unload_plugin`` first, which
    #     dispatches ``PLUGIN_UNLOADED`` and calls ``plugin.unload()`` — but calling the old
    #     module's stop function here as well is what makes "the old thread is gone" true even
    #     if a future MCDR changes that order. It is idempotent; the second call is a no-op.
    if prev_module is not None:
        carried = getattr(prev_module, "_last_report", None)
        # Duck-typed rather than ``isinstance(carried, Report)``, which can never be true across
        # a reload: unloading pops every ``mod_update_checker*`` module from ``sys.modules``
        # (MCDR's ``RegularPlugin._on_unload``), so the new module has a *different* ``Report``
        # class object and the isinstance check was always false. The live report was therefore
        # dropped on every ``!!MCDR reload plugin`` and replaced by whatever ``last_report.json``
        # held — nothing at all when ``report.write_file`` is off — leaving the admin with "no
        # check has run yet" and paying for a full check to get back to where they were.
        if carried is not None and hasattr(carried, "entries") and hasattr(carried, "generated_at"):
            _last_report = carried
        previous_players = getattr(prev_module, "_online_players", None)
        # Same reasoning: an old module's ``set`` is still a set, but a subclass or a frozenset
        # from a future version would not pass the old ``isinstance`` either.
        if previous_players is not None and hasattr(previous_players, "add") \
                and hasattr(previous_players, "__iter__"):
            with _online_players_lock:
                _online_players = previous_players
        previous_stop = getattr(prev_module, "_stop_scheduler", None)
        if callable(previous_stop):
            try:
                previous_stop()
            except Exception as error:  # noqa: BLE001 - the old module is already gone
                server.logger.debug("could not stop the previous scheduler: {}".format(error))

    _stop_event.clear()
    _config = _load_config(server)

    # ``report`` is a sibling module of this one, and MCDR's reload only builds a fresh copy of
    # the *entry* module — so anything cached over there outlives the reload. Its column widths
    # are cached per language, which is not enough to notice that a new version of the plugin
    # shipped a changed label for the same language: the columns would keep the old measurements
    # and lean over with nothing in the log. One line here removes the whole class of staleness.
    reset_cell_width_cache()
    # Same reasoning for a claim left behind by a download thread that was interrupted by the
    # reload: no transfer is running any more, so no name is in flight.
    with _inflight_lock:
        _inflight_downloads.clear()
    # And the last thing ``is_server_running`` said describes the module that is being replaced.
    _last_server_running = True

    _register_commands(server)

    if not _config.enabled:
        server.logger.info(tr("console.disabled_by_config"))
        return

    # Count the jars by listing the directory — deliberately NOT by scanning them.
    #
    # `scan_mods` reads and hashes every jar, and this runs on MCDR's plugin-loading thread,
    # so using it here would block `!!MCDR reload plugin` and MCDR's own startup for as long
    # as it takes to read the whole `mods/` folder: seconds on a real modpack, against
    # milliseconds for the handful of tiny jars a test builds. A count is all this line wants,
    # and a directory listing gives it for free. The hashing belongs in the check, which runs
    # on its own thread.
    try:
        directory = resolve_mods_directory(
            _working_directory(server), _config.server.mods_directory
        )
        if not os.path.isdir(directory):
            server.logger.warning(
                tr("console.no_mods_directory", directory=str(directory))
            )
        else:
            if (
                directory_error is _scanner_directory_error
                and iter_mod_jars is _scanner_iter_mod_jars
            ):
                jars, _disabled, unreadable = list_mod_jars(directory)
            else:
                unreadable = directory_error(directory)
                jars = [] if unreadable else iter_mod_jars(directory)[0]
            if unreadable:
                server.logger.warning(
                    tr("console.mods_unreadable", directory=str(directory), error=unreadable)
                )
            else:
                server.logger.info(
                    tr("console.loaded", count=len(jars), directory=str(directory))
                )
    except Exception as error:  # noqa: BLE001 - a broken mods folder is not fatal
        server.logger.warning("could not inspect the mods folder: {}".format(error))

    if _config.check.ignored_mods:
        server.logger.info(tr("console.ignored_mods", count=len(_config.check.ignored_mods),
                              names=", ".join(_config.check.ignored_mods[:8])))

    # Only when nothing was carried over from a reload. A reload keeps the live report, which
    # is by definition at least as fresh as the one on disk.
    if _last_report is None:
        _last_report = _load_previous_report(server, _config)

    _log_cache_summary(server, _config)

    _start_interval_scheduler(server)


def _log_cache_summary(server: PluginServerInterface, config: Config) -> None:
    """Say how many cached identifications are on disk, if there are any.

    Worth one line at startup: it is the difference between "the plugin is asking Modrinth
    about 40 mods again" and "the plugin remembered", and an admin chasing a slow check
    wants to know which it is without reading the config.
    """
    if not config.network.cache.enabled:
        return
    path = os.path.join(server.get_data_folder(), CACHE_FILE_NAME)
    if not os.path.isfile(path):
        return
    # ``isinstance`` rather than a bare ``.get``: the file is written by this plugin, but it is
    # also a file in the plugin's folder that anything can edit, and a stray ``[]`` in it used
    # to raise ``AttributeError`` straight out of ``on_load`` — a cache that was hand-edited
    # into nonsense taking the whole plugin down at startup. A log line may never be able to do
    # that, so it checks instead.
    payload = read_json(path)
    records = payload.get("records") if isinstance(payload, dict) else None
    if isinstance(records, dict) and records:
        server.logger.info(tr("console.cache_summary", records=len(records), path=path))


def on_unload(server: PluginServerInterface) -> None:
    _stop_scheduler()


def on_server_startup(server: PluginServerInterface) -> None:
    if not _config.enabled:
        return
    # Before anything else, and before the startup check's delay is waited out: a stop set the
    # stop event, which is what ends both the interval loop and that delay.
    _resume_after_stop(server)
    # What the last stop replaced. Announced here rather than at install time because there is
    # nobody listening while the server is down.
    _announce_install_reminder(server)
    if _config.check.on_server_start:
        _schedule_startup_check(server)


def on_server_stop(server: PluginServerInterface, server_return_code: int) -> None:
    """The one moment ``mods/`` may be written: nothing is reading it any more."""
    # A pending startup check would otherwise fire against a stopped server and report
    # nonsense; the event is also the natural point to drop stale player state, and a staged
    # ``!!muc confirm`` — whose whole point is that it is acted on now, not at some later stop.
    _stop_event.set()
    with _online_players_lock:
        _online_players.clear()
    _clear_pending()

    if not _config.enabled:
        return
    try:
        _install_on_stop(server)
    except Exception as error:  # noqa: BLE001 - a failed install must not break the shutdown
        server.logger.warning(tr("install.crashed", error="{}: {}".format(
            type(error).__name__, error)))

