<div align="center">

<img src="static/favicon.svg" alt="SonaLore" width="84" height="84">

# SonaLore

**From Sound to Knowledge.**

本地优先的 AI 知识工作台，从录音、课件到可追溯的学习笔记。

A local-first AI workspace for transcription, intelligent notes, and course knowledge.

[![CI](https://github.com/liuhuayaxi/SonaLore/actions/workflows/tests.yml/badge.svg)](https://github.com/liuhuayaxi/SonaLore/actions/workflows/tests.yml)
[![GitHub stars](https://img.shields.io/github/stars/liuhuayaxi/SonaLore?style=flat&color=172B42)](https://github.com/liuhuayaxi/SonaLore/stargazers)
[![Platform](https://img.shields.io/badge/macOS-Apple%20Silicon-172B42?logo=apple&logoColor=white)](#快速开始)
[![Local-first](https://img.shields.io/badge/architecture-local--first-2D8066)](#技术架构)

[产品预览](#产品预览) · [核心功能](#核心功能) · [快速开始](#快速开始) · [文档](#文档) · [反馈](https://github.com/liuhuayaxi/SonaLore/issues)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/workspace-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/readme/workspace-light.png">
  <img src="docs/assets/readme/workspace-light.png" alt="SonaLore 课程工作区：课堂记录、课程资料和任务" width="100%">
</picture>

<sub>课程工作区 · 支持白纸、暖纸与深色阅读主题，截图随系统浅色 / 深色模式切换</sub>

</div>

## 为什么选择 SonaLore？

录音不应只停留在逐字稿。SonaLore 将实时转写、AI 整理、文档理解和课程知识检索整合在同一个工作台中，让每一堂课都成为可以回听、阅读、检索和复习的知识。

- **本地优先** — 录音、笔记与课程资料默认存储在本机，语音模型可在 Apple Silicon GPU（MLX）或 Windows NVIDIA GPU（CUDA）上运行。
- **保留知识来源** — 录音时间戳、原始转写、精修结果与课件页共同构建可追溯的学习资料。
- **灵活的模型选择** — 语音识别、PDF 识别和向量检索在本机计算。AI 精修、总结、翻译和问答可分别选择模型。
- **持续积累** — 以课程为单位管理资料、课堂记录与习题，增量更新知识索引。

## 产品预览

### 课堂笔记 · 听过的内容，随时回顾

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/notes-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/readme/notes-light.png">
  <img src="docs/assets/readme/notes-light.png" alt="SonaLore 课堂笔记阅读器：左侧带时间戳的录音原文，右侧 Markdown 笔记与数学公式" width="100%">
</picture>

录音原文与 AI 笔记双栏阅读，支持时间戳回听、Markdown 与 LaTeX 公式渲染、逐段编辑和版本历史。

### 课程资料 · 把分散的知识放在一起

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/readme/documents-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/readme/documents-light.png">
  <img src="docs/assets/readme/documents-light.png" alt="SonaLore 课程资料库：课件、讲义、作业与 MinerU 识别结果" width="100%">
</picture>

通过 MinerU 4 解析课件、讲义和习题，保留原件与逐页来源，建立可以检索的课程资料库。

<sub>以上为实际应用界面截图，使用隔离环境中的示例数据，不包含真实课堂录音或个人资料。</sub>

## 核心功能

<table>
  <tr>
    <td width="50%" valign="top">
      <h3>🎙️ 实时语音转写</h3>
      麦克风录音、音视频批量导入、实时预览、AI 精修与翻译。支持暂停、恢复和带时间戳的原文回听。
    </td>
    <td width="50%" valign="top">
      <h3>📝 智能课堂笔记</h3>
      实时提纲、课后图文笔记、Markdown 与数学公式、自动保存和版本历史。
    </td>
  </tr>
  <tr>
    <td valign="top">
      <h3>🔎 课程知识检索</h3>
      在课堂转录、课件、手记和术语中检索，支持结合来源的课堂问答与复习。
    </td>
    <td valign="top">
      <h3>📄 文档理解</h3>
      集成 MinerU 4，解析 PDF、表格与公式，生成保留原页的 AI 友好 PDF。
    </td>
  </tr>
  <tr>
    <td valign="top">
      <h3>🎓 教学平台接入</h3>
      支持南邮 SmartClass 课堂回放导入和雨课堂题库只读同步，将课堂内容与习题关联。
    </td>
    <td valign="top">
      <h3>⚡ 可恢复任务流水线</h3>
      下载、转写、精修与文档解析统一调度，支持任务恢复和失败重试。
    </td>
  </tr>
  <tr>
    <td valign="top">
      <h3>🔗 笔记与资料同步</h3>
      导出 Markdown、用本地 Sharing Notes 复习，也可连接 IdeaShell（闪念贝壳）和 Google Drive。
    </td>
    <td valign="top">
      <h3>🔒 数据由你掌控</h3>
      本地存储、可配置的 AI 服务、按需加载的本地模型，以及可导出的日常资料备份。
    </td>
  </tr>
</table>

## 快速开始

**运行平台** · macOS 14 及以上（Apple Silicon）· Windows 10/11 x64（见下方「Windows」）· Linux x64（见下方「Linux」）

### 下载发布包

从 [Releases](https://github.com/liuhuayaxi/SonaLore/releases/latest) 下载对应系统的 ZIP，解压到可写位置，先安装 [uv](https://docs.astral.sh/uv/) 和 Node.js 22.13+，再运行根目录的启动入口：

| 系统 | 文件 | 启动 / 停止 |
| --- | --- | --- |
| macOS | `SonaLore-macos-arm64-版本.zip` | `Start SonaLore.command` / `Stop SonaLore.command` |
| Windows | `SonaLore-windows-x64-版本.zip` | `Start SonaLore.cmd` / `Stop SonaLore.cmd` |
| Linux | `SonaLore-linux-x64-版本.zip` | `./Start\ SonaLore.sh` / `./Stop\ SonaLore.sh` |

三个包的程序代码相同，各自只带本系统的启动脚本和依赖清单。用 `SHA256SUMS.txt` 核对下载。发布包没有开发者证书签名，首次启动需要联网安装 Python 依赖。

### 包管理器安装

提供项目自有的 Homebrew tap 和 Scoop bucket，安装固定提交的源码及启动依赖。它们没有开发者证书签名。首次启动需要联网安装 Python 依赖，模型另行下载。系统或单位策略可能要求签名，请遵循本机的安全策略。

**macOS · Apple Silicon**

```bash
brew tap liuhuayaxi/sonalore https://github.com/liuhuayaxi/SonaLore.git
brew install liuhuayaxi/sonalore/sonalore
sonalore start
```

**Windows 10/11 · x64**（已安装 Scoop 和 Git）

```powershell
scoop bucket add sonalore https://github.com/liuhuayaxi/SonaLore.git
scoop install sonalore/sonalore
sonalore start
```

首次启动完成后，运行 `sonalore prepare` 下载本地转写模型。模型放在数据目录的 `models/` 下。用 `sonalore status` 查看服务状态，更新或卸载前先运行 `sonalore stop`。用 `sonalore data` 查看数据目录。macOS 默认使用 `~/Library/Application Support/SonaLore`，Windows 默认使用 `%LOCALAPPDATA%\SonaLore`，Linux 默认使用 `~/.local/share/SonaLore`。课程文件在其中的 `library/`，配置与数据库在 `private/`。原有源码安装的资料请先导出 ZIP，按[换机与恢复](docs/portable-recovery.md)导入。不要删除原目录。

也可以在检出的 Git 仓库中用 Python 3.14 执行 `python packaging/build.py`，从当前提交生成三个平台的 ZIP 和 SHA-256 清单，输出到 `output/packages/`；在 Linux 上用 `python tests/package_smoke.py` 检查它们。macOS 和 Windows 首次启动完成后双击 **Prepare SonaLore** 下载本地模型。请保留整个解压目录。这些入口与包管理器使用相同的数据目录，支持通过 `SONALORE_DATA_DIR` 指定其他位置。ZIP 不含个人资料、Python 环境或模型。

### 直接从源码启动

安装 [uv](https://docs.astral.sh/uv/)，然后在任意检出目录从源码启动：

```bash
git clone https://github.com/liuhuayaxi/SonaLore.git
cd SonaLore
./start_sonalore.command
```

打开 **[http://127.0.0.1:8765](http://127.0.0.1:8765)**，即可进入工作台。也可以直接双击启动脚本。

新安装默认把课程资料、录音和笔记保存在程序目录的 `library/`，配置和私有数据库保存在 `local-data/`。已有资料库继续使用原路径。已设置独立数据目录或程序目录不可写时，位置见[资料库与升级说明](docs/sqlite-upgrade.md)。

要把已有资料库移到程序目录，先备份，再打开「设置 → 资料库与配置 → 使用程序目录」，核对路径后点击「迁移并保存」。共享布局会移动登记过的整个课程文件夹，包括手动添加的文件。更新程序时请保留数据目录，切勿把个人资料和登录凭证打进发布包。

打开工作台顶栏的「复习笔记」即可进入 [本地 Sharing Notes](http://127.0.0.1:8765/sharingnotes/)。它使用 Sharing Notes 的原版界面和 Liquid Glass，从当前资料库读取笔记、课堂原文、课件和已选为发布的习题。阅读进度、个人批注和 AI 历史保存在本机。

Sharing Notes 的 AI 和 MCP 需要 Node.js 22.13 或更新版本。打开「设置 → AI」填写个人 API 地址、模型和密钥，支持 Chat Completions 与 Responses。启动器在首次运行时安装 MCP 组件，也可以手动运行 `npm ci --prefix sharingnotes_local --ignore-scripts`。在「设置 → 本机 → AI 连接」生成本机 MCP 客户端的授权令牌。原有 Sharing Notes 对外发布配置可以继续用于已经部署的站点。

启动器检查所需依赖。首次使用本地 ASR 时，按需准备模型：

```bash
.venv/bin/python -m sonalore_app.model_setup prepare
```

Windows 上的本地 ASR 使用 NVIDIA 显卡（CUDA）。需要安装最新的 NVIDIA 驱动和 [Visual C++ 2015–2022 x64 运行库](https://aka.ms/vs/17/release/vc_redist.x64.exe)，缺少运行库时 PyTorch 加载 `c10.dll` 会报 `WinError 1114`；启动器会装上 CUDA 12.8 版 PyTorch（约 2.8 GB），模型约 4.7 GB，请预留 10 GB 以上磁盘空间。准备模型的命令如下，下载中断后重跑会接着下载：

```powershell
.venv\Scripts\python.exe -m sonalore_app.model_setup prepare
```

支持 BF16 的显卡（RTX 30 系及以上）使用 BF16，较老的显卡自动改用 FP16。

基础录音和本地语音转写不需要 AI API Key。在设置中配置文本 AI 服务即可启用精修、总结和课堂问答；文档识别所需的 MinerU 4 可通过 `scripts/install_mineru4.command` 安装。

<details>
<summary><b>Windows</b></summary>

需要 Windows 10/11 x64。先安装 [uv](https://docs.astral.sh/uv/getting-started/installation/)，在 PowerShell 中运行 `uv --version` 确认它已在 PATH 中。

```powershell
git clone https://github.com/liuhuayaxi/SonaLore.git
cd SonaLore
.\start_sonalore.bat
```

也可以双击 `start_sonalore.bat`，或运行 `powershell -ExecutionPolicy Bypass -File .\start_sonalore.ps1`。启动器首次运行时会用 uv 创建 Python 3.14 的 `.venv` 并安装依赖，然后打开 [http://127.0.0.1:8765](http://127.0.0.1:8765)。停止服务时运行 `.\stop_sonalore.bat` 或 `powershell -ExecutionPolicy Bypass -File .\stop_sonalore.ps1`。Windows 上的 Python 路径是 `.venv\Scripts\python.exe`。如果需要将配置、录音和私有状态指向独立目录（如隔离验收或多环境并行），可在启动和停止前设置 `$env:SONALORE_DATA_DIR = "D:\path\to\data"`。安装了 Google Chrome 时，课件 PDF 用 Chrome 打开。

Windows 版目前还有三项限制：本地 Sharing Notes 阅读器的同步接口不可用，MinerU 4 文档识别还没有经过验证，也没有 macOS 的待机省电模式。

</details>

<details>
<summary><b>Linux</b></summary>

需要 x64 系统和 `bash`、`ps`（procps）。下载发布包后运行 `./Start\ SonaLore.sh`，源码检出则运行 `./start_sonalore.command`，然后打开 [http://127.0.0.1:8765](http://127.0.0.1:8765)。

Linux 版不含本地转写运行库，请在设置中选择在线转写服务。程序保留了 NVIDIA 显卡（CUDA）的转写代码，但需要自行安装 PyTorch 和 transformers，尚未在 Linux 实机验证。系统文件选择器、复制文件到剪贴板、在文件管理器中显示和待机省电模式也不可用，页面会给出提示。

</details>

<details>
<summary><b>停止服务与升级配置</b></summary>

- 停止服务：macOS 运行 `./stop_sonalore.command`；Windows 运行 `.\stop_sonalore.bat` 或 `powershell -ExecutionPolicy Bypass -File .\stop_sonalore.ps1`。
- 工作台、课程回放与任务 API 共用 8765 端口。
- 本地 ASR 在 macOS 上使用 MLX 和 Apple Silicon GPU（不支持 Apple Neural Engine 推理），在 Windows 上使用 PyTorch 和 NVIDIA GPU（CUDA），目前均不支持自动说话人分离。旧版远程任务使用已保存的音频或原文件在本机继续处理，已完成的正文和笔记仍可查看。
- AI 支持 OpenAI Responses 和 Chat Completions 兼容接口。详情见[智能课堂使用与恢复](docs/智能课堂-使用与恢复.md)。

从旧版升级时，先用旧版停止脚本关闭服务，保留原检出中的 `library/`、`local-data/`、`app-settings.json`、`models/` 和录音目录，再用新脚本启动。如果移动了检出目录，请同步更新配置中指向该目录的绝对路径和启动快捷方式。新配置使用 `SONALORE_*` 和 `X-SonaLore-Client`；旧环境变量、请求头和课程资料元数据仍可读取。浏览器在同一个服务地址上会保留原来的草稿和偏好。

</details>

## 技术架构

```mermaid
flowchart LR
    A["录音 / 课堂回放"] --> B["语音转写"]
    B --> C["AI 精修"]
    D["PDF / 课件"] --> E["MinerU 解析"]
    F["课堂习题"] --> G["题库"]
    C --> H["课程知识库"]
    E --> H
    G --> H
    H --> I["智能笔记 · 问答 · 复习"]
```

| 模块 | 技术 |
| --- | --- |
| 应用服务 | Python · FastAPI · WebSocket |
| 本地推理 | MLX · Qwen3-ASR-1.7B BF16 |
| 文档理解 | MinerU 4 · 逐页结构化结果 |
| 知识检索 | 课程级增量索引 · Qwen3-Embedding-0.6B |
| AI 服务 | OpenAI Chat Completions · Responses |
| 阅读与归档 | HTML / CSS / JavaScript · Markdown · KaTeX · AAC |

## 文档

| 使用场景 | 指南 |
| --- | --- |
| 智能课堂与配置恢复 | [使用说明](docs/智能课堂-使用与恢复.md) |
| SQLite 数据库与跨盘迁移 | [升级、恢复与隔离验收](docs/sqlite-upgrade.md) |
| PDF 解析和课程资料 | [课程资料库](docs/课程资料库设计与使用.md) |
| 雨课堂习题 | [题库同步](docs/雨课堂题库.md) |
| SmartClass 回放 | [回放跳转](docs/SmartClass油猴回放跳转.md) |
| 图文笔记与复习 | [使用说明](docs/ILLUSTRATED_NOTES.md) |
| 后台任务与恢复 | [任务中心](docs/TASK_CENTER.md) |
| 云端备份 | [Google Drive 备份](docs/google-drive-backup.md) |

<details>
<summary><b>开发者：目录结构与回归测试</b></summary>

```text
SonaLore/
├── app.py             # 应用入口与任务编排
├── sonalore_app/      # ASR、AI、知识检索与数据管理
├── static/            # Web 工作台
├── scripts/           # 启动、模型和维护工具
├── prompts/           # AI 提示词
├── tests/             # 隔离回归与浏览器测试
└── docs/              # 使用与开发文档
```

准备依赖后，在隔离环境中运行核心回归：

```bash
.venv/bin/python -m unittest discover -s tests -q
node --test tests/*.cjs
.venv/bin/python tests/standby_acceptance.py   # 待机与唤醒，macOS 和 Linux 可用
```

CI 只使用 Linux。发布新版本：先写好 `docs/releases/版本.md` 并合并到 main，再在 Actions 中运行 **Release** 工作流；测试和三个平台的包检查全部通过后才会创建 Release。

浏览器验收见[测试文档](tests/browser/README.md)，持续集成见 [GitHub Actions](https://github.com/liuhuayaxi/SonaLore/actions/workflows/tests.yml)。

</details>

## 隐私与数据

本地优先不等于全部功能离线。启用外部 AI、教学平台或第三方同步时，对应资料会按配置发送到目标服务。请谨慎配置访问凭证、API Key 和备份权限，勿公开分享包含凭证的备份文件。

## 许可证

SonaLore 项目自有代码采用 [PolyForm Noncommercial License 1.0.0](LICENSE)（`PolyForm-Noncommercial-1.0.0`）。学生个人学习、学校及其他教育机构可按许可条款免费使用。非商业用途可以使用、修改和分发代码，分发时须随附许可文本或官方许可链接，并保留适用的版权声明。

公开许可证未涵盖的商业用途须事先取得权利人的书面授权。可通过 [GitHub Issues](https://github.com/liuhuayaxi/SonaLore/issues) 联系项目维护者。随仓库分发的第三方组件沿用各自的许可证。

## 致谢

本地 Sharing Notes 界面及阅读逻辑来自 Sharing Notes（源码基于 `7a726e2`），与外部站点分别部署。

感谢 [Qwen3-ASR](https://github.com/QwenLM/Qwen3-ASR)、[MLX](https://github.com/ml-explore/mlx)、[MinerU](https://github.com/opendatalab/MinerU) 等项目提供的技术基础。各模型、依赖及第三方服务遵循各自的许可和使用条款。

---

<div align="center">

<strong>SonaLore · 让声音成为知识。</strong>

欢迎通过 [Issues](https://github.com/liuhuayaxi/SonaLore/issues) 反馈问题或提出功能建议。

</div>
