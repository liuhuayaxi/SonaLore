# SonaLore 项目说明（给 Claude）

课堂录音/回放 → 转写 → AI 修正 → 课堂笔记（Markdown）→ 自动推送到闪念贝壳（IdeaShell）。后端 FastAPI（`app.py` + `sonalore_app/`），前端 `static/`，脚本 `scripts/`，测试 `tests/`。智能课堂导入服务挂在 `/course`（`sonalore_app/smartclass_service.py`）。

## 开发流程（重要）
- **线上服务从安装时所在的主工作树由 launchd 运行**，代码在待机唤醒/重启时重载。**不要直接改正在运行的主工作树**；用 git worktree 开发，测试通过后再合并。
- 测试（在 worktree 根目录）：`.venv/bin/python -m unittest discover -s tests`（约 90 秒，`tests/isolation.py` 隔离数据并禁网）与 `node --test tests/*.cjs`。不要跑 `tests/browser`。
- CI 只在 Linux 上跑，不要再加 macOS / Windows 机器。macOS 待机逻辑用 `.venv/bin/python tests/standby_acceptance.py` 验收（Linux 上自动使用 `tests/linux_kqueue` 模拟）。
- 发布：写 `docs/releases/<版本>.md` 并合并到 main，再运行 `Release` 工作流（版本形如 `2026.12.23`）。三个平台的包由 `packaging/build.py` 生成、`tests/package_smoke.py` 检查。
- 不要对运行中的服务发 POST/PUT/PATCH/DELETE 做试验（会真实推送/发布）；只读 GET 可以。
- 绝不打印密钥、令牌、Cookie。

## HTTP API 规则
- 服务地址 `http://127.0.0.1:8765`；所有写请求必须带 `Origin: http://127.0.0.1:8765`。
- 另需 `X-SonaLore-Client` 头，按路由器不同：`/api/tasks/*` → `task-center`；`/course/*`（智能课堂）→ `smartclass`；资料库 `course_file_routes` → `course-files`；`library_backup` → `library-backup`；`drive_backup` → `drive-backup`。录音/上传/IdeaShell 推送接口只需 Origin。
- 常用：`GET /api/health`、`GET /api/tasks`、`POST /api/tasks/bulk-action`、`GET /api/library?limit=100`、`GET /api/recordings/{id}`（返回 `{session}`）、`POST /api/upload-jobs?background=true`、`POST /course/api/import {ids}`。

## 推送 / 发布规则
- 新笔记由 IdeaShell **自动推送队列**（`local-data/ideashell-auto-push.json`）处理，通常无需手动。
- 手动推送：先 `preview` 再 `push`，带 `preview_digest`/`assets_digest`，`include_audio:false`，沿用该笔记上次的 `content_mode`。
- `ideashell_sync.create_operation.status` 为 `sending`/`unknown` 时**绝不重推**。成功回执后**不要回读校验**。遇 429/502 退避重试，逐条串行并留间隔。
- 用户偏好：笔记只要 Markdown，不要笔记 PDF（该功能正在移除；课件/资料 PDF 不受影响）。

## 智能课堂待导入规则
- 默认导入最近 3 天的课次，排除：习概、毛概、就业指导、另一位老师的物理光学回放（`replays:950b05c5fefb1407d701`）；微机周四 15:35 的课隔周跳过（以 2026-10-29 为起点每 14 天一次）。规则在 `local-data/smartclass/import-rules.json`，可在 /course/ 页面编辑。
- 由 `scripts/sonalore.py pending/import` 按此规则处理（服务端 `/course/api/pending` 给出 items 与 hidden）。

## 数据位置
- 录音位于用户在设置中选择的资料库；共享课程布局使用 `<资料库>/<课程>/上课录音/<课次>/session.json`。私有数据与队列默认在项目的 `local-data/`；日志为 `server.log`。

## 命令行助手 `scripts/sonalore.py`（仅标准库，写操作默认 dry-run，`--yes` 执行）
`status` · `pending [--days 3]` · `import [--days 3] [--yes]` · `follow [--timeout]` · `resume [--yes]` · `push --local-changes|--ids … [--yes]` · `doctor` · `add-audio PATH --course 课程 --date YYYY-MM-DD --start HH:MM [--end HH:MM] [--yes]`。
项目技能在 `.claude/skills/`：sonalore-today、sonalore-repush、sonalore-backfill-audio、sonalore-doctor。

## `sharingnotes_local` 上游同步规范（给 AI）
- `sharingnotes_local/hosting/src/` 是独立上游仓库 `../sharingnotes/hosting/src/` 的本地只读阅读器副本；同步时**只修改 `SonaLore/sharingnotes_local/`，绝不反向改写 `../sharingnotes`**。
- 每次同步或修改 `sharingnotes_local/` 前后，运行 `.venv/bin/python scripts/check_sharingnotes_sync.py --strict` 检查漂移：
  - **非白名单模块**（未列在 `scripts/sharingnotes_sync_allowlist.json`）：必须与 `../sharingnotes/hosting/src/` 保持字节一致，上游更新后直接覆盖同步。
  - **白名单模块**（见 `scripts/sharingnotes_sync_allowlist.json`）：仅保留 `LOCAL_READER`、`/sharingnotes` 前缀、本地数据布局与免登录/单用户差异；若上游修复了 Bug 或变更了协议/接口（如 `mcp.js`、`credentials.js`），须人工合并进本地副本，并在必要时同步 `sharingnotes_local/hosting/server.js`。
- 同步完成后必须执行两步验收：
  1. `node --test tests/test_sharingnotes_local.cjs` 全部通过；
  2. `.venv/bin/python scripts/check_sharingnotes_sync.py --update-baseline` 刷新基线，再用 `--strict` 确认退出码为 0。
