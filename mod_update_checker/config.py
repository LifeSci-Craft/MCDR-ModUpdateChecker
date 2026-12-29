"""Configuration schema, validation, healing and option translation.

Holds the ten ``Serializable`` configuration sections, legacy flat-name migration
warnings, numeric range clamping, and the helpers that turn ``Config`` into
checker/download/report parameters.
"""

import json
import os
import threading
import time
from pathlib import Path
from typing import (
    Any,
    Callable,
    ClassVar,
    Dict,
    List,
    Optional,
    Tuple,
    Type,
)

from mcdreforged.api.all import PluginServerInterface, Serializable

from . import i18n
from .checker import USER_AGENT, CheckOptions
from .downloads import resolve_folder as resolve_download_folder_path
from .jsonfile import read_json
from .projectmap import MAP_FILE_NAME, resolve_map_file
from .report import Report
from .scanner import resolve_mods_directory
from .upstream import HttpClient, RateLimiter

CONFIG_FILE_NAME = "config.json"
REPORT_FILE_NAME = "last_report.json"
REPORT_TEXT_FILE_NAME = "last_report.txt"
CACHE_FILE_NAME = "resolve-cache.json"
DOWNLOAD_LEDGER_FILE_NAME = "download-manifest.json"
INSTALL_REPORT_FILE_NAME = "last-install.json"

#: Both spellings are registered so an admin does not have to guess which one is canonical.
ROOT_LITERALS = ("!!modupdate", "!!muc")

NOTIFY_MAX_UPDATES = 6
DOWNLOAD_LOG_LIMIT = 20
CONFIRM_TIMEOUT_SECONDS = 120
ALL_TARGET = "all"
BULK_PLAN_ROWS = 8
CLEANUP_PLAN_ROWS = 8
AMBIGUOUS_NAMES = 6

Translator = Callable[..., str]


class _Grouped(Serializable):
    """A config section whose subsections are rebuilt on every construction.

    MCDR materialises a nested default with ``copy.copy``, which is shallow: two ``Config``
    objects would *share the contents* of every nested list, and appending to one would change
    the other — and the class attribute, and therefore every config built afterwards. A
    section that owns a list has to therefore build it again per instance.
    """

    _NESTED: ClassVar[Dict[str, Type[Serializable]]] = {}

    def __init__(self) -> None:
        super().__init__()
        for name, section in type(self)._NESTED.items():
            setattr(self, name, section())


class ServerConfig(_Grouped):
    """What to look at: which folder, for which loader and game version."""

    mods_directory: str = ""
    """mods 目录。留空 = 服务端工作目录下的 ``mods``。相对路径按服务端目录解析。"""

    loader: str = "fabric"
    """要过滤的加载器：fabric / quilt / neoforge / forge。"""

    mc_version: str = "auto"
    """Minecraft 版本。``auto`` = 从服务端输出、日志、Mod 元数据依次推断。"""


class CheckConfig(_Grouped):
    """When a check runs, and what counts as an update."""

    on_server_start: bool = True
    """服务端启动完成后自动检查一次，结果写进控制台日志。"""

    start_delay_seconds: int = 60
    """开服后延迟多少秒再检查，避免和 Mod 加载抢资源。"""

    interval_hours: int = 0
    """定时检查间隔（小时）。``0`` = 关闭定时检查。"""

    include_beta: bool = False
    """是否把 beta 版本也算作「可用更新」。默认只认正式版。"""

    include_alpha: bool = False
    """是否把 alpha 版本也算作「可用更新」。"""

    ignored_mods: List[str] = []
    """**完全不做更新检测**的 Mod。可填 mod id、jar 文件名，或去掉 ``.jar`` 的文件名，
    不区分大小写，忽略空格与符号（``Fabric-API`` 与 ``fabricapi`` 等价）。"""


class ReportConfig(_Grouped):
    """How a result reaches you. The checks below never change what is scanned."""

    updates_only: bool = True
    """自动检查时只在「有需要处理的项」时才输出完整提醒，否则只留一行。"""

    on_admin_join: bool = True
    """管理员上线时把结果单独发给他（必要时先查一次）。"""

    admin_permission: int = 3
    """多少权限等级算「管理员」，即上面那条通知的收件人。MCDR 等级 3 = admin，2 = helper。"""

    reuse_report_minutes: int = 1440
    """管理员上线时，多久以内的上次检查结果可以直接复用而不重新查。``0`` = 每次都重新检查。"""

    in_game: bool = False
    """发现更新时，是否在游戏内**广播**给在线管理员。默认关闭，避免打扰玩家。"""

    in_game_permission: int = 3
    """游戏内广播的最低 MCDR 权限等级。"""

    write_file: bool = True
    """把每次检查的结果写成 JSON / 文本文件，便于外部脚本或事后排查。"""


class ModrinthConfig(_Grouped):
    enabled: bool = True
    """是否查询 Modrinth。"""

    api_base: str = ""
    """API 地址。留空 = 官方 ``https://api.modrinth.com/v2``；可改成镜像。"""


class SourcesConfig(_Grouped):
    """Where updates are looked up."""

    _NESTED: ClassVar[Dict[str, Type[Serializable]]] = {"modrinth": ModrinthConfig}

    modrinth: ModrinthConfig = ModrinthConfig()

    manual_map: str = MAP_FILE_NAME
    """自己写的「哪个 jar 对应哪个项目」清单的文件名，放在插件数据文件夹里。填 ``""`` 即关闭。"""


class CleanupConfig(_Grouped):
    """The other optional half: what to do about the ``.old`` backups left in ``mods/``."""

    allow_delete: bool = False
    """是否允许删除类指令真的删东西（``!!muc delete`` / ``!!muc cleanup`` / 确认它们）。"""

    enabled: bool = False
    """是否主动提醒清理已过期的备份。**默认关闭，而且要先打开 ``allow_delete``。**"""

    max_age_days: int = 30
    """备份存在多少天之后算「过期」。``0`` = 任何备份都立刻算过期。"""


class DownloadConfig(_Grouped):
    """The optional half: fetching newer builds into the plugin's own folder."""

    enabled: bool = False
    """发现更新时，自动把新版本从 Modrinth 下载到插件数据文件夹的子文件夹里。"""

    folder_name: str = "downloads"
    """下载到哪个子文件夹。这里填的是**单个文件夹名，不是路径**（如 ``downloads``）。"""

    max_size_mb: int = 128
    """单个文件的大小上限（MB）。超过就跳过并说明原因。"""

    install_on_stop: bool = False
    """服务端停止后，把已下载的新版本装进 ``mods/``，旧 jar 改名为 ``<原名>.old`` 保留。"""

    retries: int = 3
    """下载失败后**额外**重试几次。总尝试次数 = 1 + 该值（默认 3 → 最多尝试 4 次）。"""


class CacheConfig(_Grouped):
    enabled: bool = True
    """缓存「Modrinth 无法识别的 jar 哈希」，避免每次开服重复搜索。"""

    ttl_hours: int = 24
    """识别缓存的有效期（小时）。``0`` = 永不过期；要彻底关闭请用 ``enabled``。"""


class NetworkConfig(_Grouped):
    """HTTP tuning. The defaults are deliberately conservative."""

    _NESTED: ClassVar[Dict[str, Type[Serializable]]] = {"cache": CacheConfig}

    timeout_seconds: int = 20
    """单次 HTTP 请求超时（秒）。"""

    retries: int = 3
    """单次查询失败重试次数（含 429 限流与网络错误）。"""

    concurrent_requests: int = 4
    """并发请求数。调大更快也更容易触发上游限流。"""

    requests_per_minute: int = 240
    """自限速：每分钟最多多少次请求。Modrinth 官方上限是 300，留出余量。"""

    cache: CacheConfig = CacheConfig()


class Config(_Grouped):
    """The plugin's config file."""

    _NESTED: ClassVar[Dict[str, Type[Serializable]]] = {
        "server": ServerConfig,
        "check": CheckConfig,
        "report": ReportConfig,
        "sources": SourcesConfig,
        "download": DownloadConfig,
        "cleanup": CleanupConfig,
        "network": NetworkConfig,
    }

    enabled: bool = True
    """总开关。关掉后只保留命令，不做任何自动检查。"""

    language: str = i18n.AUTO
    """消息语言。``auto`` = 跟随 MCDR 的 language 设置；也可写 zh_cn / en_us。"""

    command_permission_level: int = 3
    """执行 ``!!modupdate`` 所需的最低 MCDR 权限等级。"""

    server: ServerConfig = ServerConfig()
    """扫描对象：目录、加载器、游戏版本。"""

    check: CheckConfig = CheckConfig()
    """更新检测：什么时候查、什么算更新、哪些 Mod 不查。"""

    report: ReportConfig = ReportConfig()
    """结果怎么送到你手上：控制台、报告文件、游戏内通知。"""

    sources: SourcesConfig = SourcesConfig()
    """去哪里查更新（目前只有 Modrinth）。"""

    download: DownloadConfig = DownloadConfig()
    """可选：把新版本下载到插件自己的文件夹（默认关闭，且从不写入 mods/）。"""

    cleanup: CleanupConfig = CleanupConfig()
    """可选：清理安装时留下的 ``.old`` 备份（默认关闭，只提醒不自动删）。"""

    network: NetworkConfig = NetworkConfig()
    """HTTP 超时、重试、并发与限速、识别缓存。"""


_LEGACY_FLAT_OPTIONS: Dict[str, str] = {
    "mods_directory": "server.mods_directory",
    "loader": "server.loader",
    "mc_version": "server.mc_version",
    "check_on_server_start": "check.on_server_start",
    "start_check_delay_seconds": "check.start_delay_seconds",
    "check_interval_hours": "check.interval_hours",
    "include_beta": "check.include_beta",
    "include_alpha": "check.include_alpha",
    "ignored_mods": "check.ignored_mods",
    "notify_on_updates_only": "report.updates_only",
    "check_on_admin_join": "report.on_admin_join",
    "admin_join_permission": "report.admin_permission",
    "admin_join_max_report_age_minutes": "report.reuse_report_minutes",
    "notify_in_game": "report.in_game",
    "notify_in_game_permission": "report.in_game_permission",
    "write_report_file": "report.write_file",
    "use_modrinth": "sources.modrinth.enabled",
    "modrinth_api_base": "sources.modrinth.api_base",
    "download_updates": "download.enabled",
    "download_folder_name": "download.folder_name",
    "download_max_size_mb": "download.max_size_mb",
    "download_retries": "download.retries",
    "http_timeout_seconds": "network.timeout_seconds",
    "http_retries": "network.retries",
    "concurrent_requests": "network.concurrent_requests",
    "requests_per_minute": "network.requests_per_minute",
    "use_resolve_cache": "network.cache.enabled",
    "resolve_cache_ttl_hours": "network.cache.ttl_hours",
}

_NUMERIC_RANGES: Tuple[Tuple[str, int, int], ...] = (
    ("check.start_delay_seconds", 0, 3600),
    ("check.interval_hours", 0, 720),
    ("download.max_size_mb", 1, 8192),
    ("download.retries", 0, 10),
    ("network.concurrent_requests", 1, 32),
    ("network.requests_per_minute", 0, 1000),
    ("network.retries", 0, 10),
    ("network.timeout_seconds", 1, 300),
    ("network.cache.ttl_hours", 0, 8760),
    ("cleanup.max_age_days", 0, 3650),
    ("command_permission_level", 0, 4),
    ("report.admin_permission", 0, 4),
    ("report.in_game_permission", 0, 4),
    ("report.reuse_report_minutes", 0, 43200),
)


def _config_path(server: PluginServerInterface) -> str:
    return os.path.join(server.get_data_folder(), CONFIG_FILE_NAME)


def warn_about_flat_legacy_options(
    server: PluginServerInterface, raw: Dict[str, Any], tr: Translator
) -> bool:
    """Say so if the file still uses the old flat option names."""
    found = [name for name in _LEGACY_FLAT_OPTIONS if name in raw]
    if not found:
        return False
    moves = ", ".join(
        "{} -> {}".format(name, _LEGACY_FLAT_OPTIONS[name]) for name in sorted(found)
    )
    server.logger.warning(tr("console.config_flat_legacy", count=len(found), moves=moves))
    return True


def _leaf_paths(node: Any, prefix: str = "") -> List[str]:
    """Every scalar in a config dict, as a ``section.option`` dotted path."""
    paths: List[str] = []
    if not isinstance(node, dict):
        return paths
    for key, value in node.items():
        path = "{}.{}".format(prefix, key) if prefix else str(key)
        if isinstance(value, dict):
            paths.extend(_leaf_paths(value, path))
        else:
            paths.append(path)
    return paths


def _file_leaf_paths(path: str) -> Optional[List[str]]:
    """The same, read from a file: ``None`` when nothing readable is there."""
    data = read_json(path)
    return _leaf_paths(data) if isinstance(data, dict) else None


def report_config_file_state(
    server: PluginServerInterface,
    config: Config,
    path: str,
    existed_before: bool,
    leaves_before: Optional[List[str]],
    legacy_rebuilt: bool,
    tr: Translator,
) -> None:
    """One line about the file itself — created, completed, or refusing to change."""
    after = _file_leaf_paths(path)
    if not existed_before:
        if after is not None:
            server.logger.info(tr("console.config_created", path=path, count=len(after)))
        return
    if legacy_rebuilt:
        return
    if leaves_before is None or after is None:
        return
    added = sorted(set(after) - set(leaves_before))
    if added:
        server.logger.info(
            tr(
                "console.config_completed",
                count=len(added),
                names=", ".join(added[:8]),
                path=path,
            )
        )
        return
    missing = sorted(set(_leaf_paths(config.serialize())) - set(after))
    if missing:
        server.logger.warning(
            tr(
                "console.config_incomplete",
                count=len(missing),
                names=", ".join(missing[:8]),
                path=path,
            )
        )


def _precheck_config(raw: Dict[str, Any]) -> Optional[str]:
    """Why MCDR would refuse this config, or ``None`` when it will accept it."""
    try:
        Config.deserialize(raw)
    except Exception as error:  # noqa: BLE001 - any type or value mismatch is the same outcome
        detail = "{}: {}".format(type(error).__name__, error)
        field = _first_bad_option(raw, Config)
        if field:
            return "{} ({})".format(detail, field)
        return detail
    return None


def _first_bad_option(raw: Dict[str, Any], target_class: Any) -> str:
    """Which option MCDR refuses in ``raw``, as ``option: <path>``, or ``""`` when unknown."""
    if not isinstance(raw, dict):  # pragma: no cover - the caller checked this already
        return ""

    def refuses(candidate: Dict[str, Any]) -> bool:
        try:
            target_class.deserialize(candidate)
        except Exception:  # noqa: BLE001 - the same gate :func:`_precheck_config` uses
            return True
        return False

    def locate(
        mapping: Dict[str, Any],
        wrap: Callable[[Dict[str, Any]], Dict[str, Any]],
        prefix: str,
    ) -> str:
        for key, value in mapping.items():
            path = "{}.{}".format(prefix, key) if prefix else str(key)
            if not refuses(wrap({key: value})):
                continue
            if isinstance(value, dict):
                found = locate(
                    value,
                    lambda sub, _k=key: wrap({_k: sub}),
                    path,
                )
                return found or "option: {}.*".format(path)
            return "option: {}".format(path)
        return ""

    return locate(raw, lambda sub: sub, "")


def clamp_and_report(
    server: PluginServerInterface, config: Config, tr: Translator
) -> List[str]:
    """Bring out-of-range numbers back into range, and say which ones and to what."""
    changed: List[str] = []
    for path, minimum, maximum in _NUMERIC_RANGES:
        parts = path.split(".")
        target: Any = config
        missing = False
        for part in parts[:-1]:
            target = getattr(target, part, None)
            if target is None:
                missing = True
                break
        if missing:
            continue
        name = parts[-1]
        value: Any = getattr(target, name)
        try:
            number = int(value)
        except (TypeError, ValueError):
            number = minimum
        if number < minimum:
            used = minimum
        elif number > maximum:
            used = maximum
        else:
            continue
        setattr(target, name, used)
        changed.append(path)
        server.logger.warning(
            tr(
                "console.config_clamped",
                option=path,
                value=value,
                used=used,
                minimum=minimum,
                maximum=maximum,
            )
        )
    return changed


def load_config(
    server: PluginServerInterface,
    apply_language: Callable[[PluginServerInterface, Config], None],
    tr: Translator,
) -> Config:
    """Load the config, keeping a backup if the file had to be rebuilt."""
    path = _config_path(server)
    existed = os.path.isfile(path)
    leaves_before: Optional[List[str]] = None
    legacy_rebuilt = False
    rejected: Optional[str] = None
    if existed:
        try:
            with open(path, "r", encoding="utf-8-sig") as handle:
                raw = json.load(handle)
            if not isinstance(raw, dict):
                raise ValueError("config root must be a JSON object")
            rejected = _precheck_config(raw)
            if rejected is None:
                leaves_before = _leaf_paths(raw)
                legacy_rebuilt = warn_about_flat_legacy_options(server, raw, tr)
        except (OSError, ValueError) as error:
            rejected = "{}: {}".format(type(error).__name__, error)

    if rejected is not None:
        backup = "{}.broken.{}".format(path, time.strftime("%Y%m%d-%H%M%S"))
        try:
            os.replace(path, backup)
        except OSError:
            backup = path
        server.logger.warning(
            tr("console.config_invalid", backup=backup) + " ({})".format(rejected)
        )

    config = server.load_config_simple(
        CONFIG_FILE_NAME, target_class=Config, echo_in_console=False
    )
    if not isinstance(config, Config):
        config = Config.get_default()

    apply_language(server, config)
    clamp_and_report(server, config, tr)
    if rejected is None:
        report_config_file_state(server, config, path, existed, leaves_before, legacy_rebuilt, tr)
    return config


def _check_options(config: Config, mc_version: Optional[str], loader: str) -> CheckOptions:
    return CheckOptions(
        loader=loader,
        mc_version=mc_version,
        include_beta=config.check.include_beta,
        include_alpha=config.check.include_alpha,
        use_modrinth=config.sources.modrinth.enabled,
        modrinth_base=config.sources.modrinth.api_base,
        ignored_mods=list(config.check.ignored_mods),
        timeout=max(1.0, float(config.network.timeout_seconds)),
        retries=max(0, int(config.network.retries)),
        workers=max(1, int(config.network.concurrent_requests)),
        requests_per_minute=max(0, int(config.network.requests_per_minute)),
        use_cache=bool(config.network.cache.enabled),
        cache_ttl_hours=max(0.0, float(config.network.cache.ttl_hours)),
    )


def _working_directory(server: PluginServerInterface) -> str:
    """MCDR's configured Minecraft server folder."""
    try:
        mcdr_config = server.get_mcdr_config()
    except Exception:  # noqa: BLE001 - fall back to MCDR's own directory
        return "."
    if isinstance(mcdr_config, dict):
        value = mcdr_config.get("working_directory")
        if isinstance(value, str) and value:
            return value
    return "."


def manual_map_path(
    server: PluginServerInterface, config: Config, tr: Translator
) -> Optional[Path]:
    """Where the admin's project map lives, or ``None`` when disabled or unusable."""
    path, reason = resolve_map_file(server.get_data_folder(), config.sources.manual_map)
    if path is None:
        if reason != "disabled":
            server.logger.warning(
                tr("console.manual_map_rejected", value=config.sources.manual_map)
            )
        return None
    return path


def _load_previous_report(
    server: PluginServerInterface, config: Config
) -> Optional[Report]:
    """Read back the report the last run wrote, so a restart does not discard the window."""
    if not config.report.write_file:
        return None
    path = os.path.join(server.get_data_folder(), REPORT_FILE_NAME)
    data = read_json(path)
    return Report.from_dict(data) if data is not None else None


def _report_still_applies(
    report: Report, config: Config, server: PluginServerInterface
) -> bool:
    """Whether a stored report still describes the server in front of us."""
    expected = str(
        resolve_mods_directory(
            _working_directory(server), config.server.mods_directory
        )
    )
    if report.mods_directory != expected:
        return False

    configured_loader = (config.server.loader or "").strip().lower()
    if (
        configured_loader
        and configured_loader != i18n.AUTO
        and report.server.loader != configured_loader
    ):
        auto_corrected = (
            configured_loader == ServerConfig.loader
            and report.server.loader_source in ("mods", "log")
        )
        if not auto_corrected:
            return False

    pinned = (config.server.mc_version or "").strip()
    if pinned and pinned.lower() != i18n.AUTO and report.server.mc_version != pinned:
        return False
    return True


def resolve_download_folder(
    server: PluginServerInterface, config: Config
) -> Tuple[Optional[Path], str]:
    """Where the downloads go, or ``None`` plus a reason."""
    try:
        base = Path(server.get_data_folder())
    except Exception as error:  # noqa: BLE001 - an unusable data folder is worth reporting
        return None, "no-data-folder: {}".format(error)
    return resolve_download_folder_path(base, config.download.folder_name)


_DOWNLOAD_LIMITERS: Dict[int, RateLimiter] = {}
_DOWNLOAD_LIMITERS_LOCK = threading.Lock()


def _download_rate_limiter(per_minute: int) -> RateLimiter:
    """The shared limiter for ``per_minute`` requests a minute, creating it on first use."""
    rate = max(0, int(per_minute))
    with _DOWNLOAD_LIMITERS_LOCK:
        limiter = _DOWNLOAD_LIMITERS.get(rate)
        if limiter is None:
            limiter = RateLimiter(rate)
            _DOWNLOAD_LIMITERS[rate] = limiter
        return limiter


def _make_http_client(config: Config) -> HttpClient:
    """A client for the download host, mirroring the checker's settings."""
    return HttpClient(
        user_agent=USER_AGENT,
        timeout=max(30.0, float(config.network.timeout_seconds)),
        retries=0,
        rate_limiter=_download_rate_limiter(config.network.requests_per_minute),
        logger=None,
    )
