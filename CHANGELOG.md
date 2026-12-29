# CHANGELOG

本插件所有值得一提的变更都记录在此。

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

**本文件只保留最新一个版本的条目**，更早版本的记录见
[GitHub Releases](https://github.com/LifeSci-Craft/MCDR-ModUpdateChecker/releases)。

---

## v1.6.3

### 修复

- **频道回退补全 Minecraft 版本校验**：当更新接口返回被 `include_beta=False` 排除的测试版并回退查找稳定版时，严格校验 `server.mc_version`，不再推荐或下载不兼容 MC 版本的 Mod。
- **手动映射与按名搜索对齐频道及兼容性判定**：关闭测试版频道时不再回退推荐测试版，且不再为不兼容构建写入下载元数据。
- **修复已消费但残留下载文件清理失效**：解决安装后先 `forget` 再按当前账本清扫导致已消费下载文件永远无法清理的逻辑反转问题；`_retire_older_download` 对空 SHA-1 拒绝无校验删除。
- **并发、缓存与边界修复**：`_online_players` 遍历加锁；`!!muc summary` / `!!muc check` 界面按钮保持用户实际命令别名；修复 `versioning.compare` 破坏传递性、`serverinfo._lower_bounds` 解析带空格上界、非 Fabric 服复用报告缓存失效，以及 `HttpClient._read_body` 按上限分块读取并修复会话跟踪。
- 修正语言包中残留的过时「两个平台」提示文案。

### 性能与优化

- **消除重复哈希与账本写盘**：候选下载路径去重、复用 1 MiB 分块哈希、已校验下载跳过重复重算；`DownloadLedger.save()` 在无变更时跳过写盘。
- **检查器并发与连接复用**：手动映射改为线程池并发与目标去重，合并项目版本回查请求并在整轮检查中复用同一线程池以提升 TLS / Keep-Alive 复用率；启动扫描避免重复遍历 `mods/`。
- 从 `__init__.py` 拆出 `config.py` 与 `screens.py`（保持 Python 3.8 兼容底线），合并重复原子写盘逻辑并补充回归测试。

### 打包与工程

- 打包器剥离类属性 docstring、修复 `ZipInfo` 写入未生效的 `compresslevel=9` 并去除包内 JSON 多余空白；不再将 `CHANGELOG.md` 打入 `.mcdr`（产物由 94,443 B 缩减至 91,116 B）。

### 验证

- CI 单元与真实 MCDR 端到端测试全部通过（Python 3.10 / 3.13 及 Python 3.8 语法/标准库底线检查）。
- 变异检查 **12 条全部被抓**。
- 真实 MCDR **2.13.0 / 2.14.1 / 2.15.0 / 2.15.7 / 2.16.0** 五版本矩阵通过。
- 产物按 `pack.py` 重建可复现，通过 `tools/check_artifact.py` 校验。
