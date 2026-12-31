# CHANGELOG

本插件所有值得一提的变更都记录在此。

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

**本文件只保留最新一个版本的条目**，更早版本的记录见
[GitHub Releases](https://github.com/LifeSci-Craft/MCDR-ModUpdateChecker/releases)。

---

## v1.6.4 - 2026-12-31

### 修复

- **修复跨 Minecraft 版本更新判定遗漏与误判**：当服务端升级大版本（如 `26.3` → `26.4.1`）且目标版本存在适配构建时，不再因本地与上游版本号写法不同（如 `0.26.6+mc26.3` 与 `mc26.4-0.27.1-fabric`）、同版本号重建或新分支版本号更低而误判为 `local_ahead` 或 `up_to_date`；同时新增跨版本提示 `note.cross_mc_version` 并抑制重复的 `note.mc_mismatch` 提示。
- **修正 `!!muc check` 统计口径**：汇总行「共检查 N 个 jar」不再将 `mods/` 中残留的 `.old` 旧版备份计入总数，与 `!!muc status` 及 `report.total_jars` 保持一致。

### 验证

- 本地单元与文档测试通过（Python 3.14.7 / pytest 9.2.0，895 项非 e2e 测试全部通过），`tests/test_e2e.py` 真实 MCDR 端到端测试 **2/2** 通过（123.11s）。
- `tools/check_python_floor.py` 通过（56 个文件符合 Python 3.8 语法与注解底线）。
- `tools/mutation_check.py` 变异检查 **12/12 全部捕获**。
- `pack.py` 打包及 `tools/check_artifact.py` 校验通过（21 个文件，91,580 B，`sha256: abe9020ad14d57856aa993608abd699ac4c244361b542bd13d3079101b160754`）。
- 跨版本 MCDR 矩阵与 `ruff` 未在本地运行，将在 PR CI 中执行核验。
