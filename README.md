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

<sub>课程工作区 · 支持浅色、暖纸与深色阅读主题</sub>

</div>

## 为什么选择 SonaLore？

录音不应只停留在逐字稿。SonaLore 将实时转写、AI 整理、文档理解和课程知识检索整合在同一个工作台中，让每一堂课都成为可以回听、阅读、检索和复习的知识。

- **本地优先** — 录音、笔记与课程资料默认存储在本机，语音模型可在 Apple Silicon GPU 上运行。
- **保留知识来源** — 录音时间戳、原始转写、精修结果与课件页共同构建可追溯的学习资料。
- **灵活的模型选择** — 本地与远程推理可配置，AI 精修、总结、翻译和问答分别选择模型。
- **持续积累** — 以课程为单位管理资料、课堂记录与习题，增量更新知识索引。

## 产品预览

### 课堂笔记 · 听过的内容，随时回顾

<img src="docs/assets/readme/notes.png" alt="SonaLore 课堂笔记阅读器：左侧带时间戳的录音原文，右侧 Markdown 笔记与数学公式" width="100%">

录音原文与 AI 笔记双栏阅读，支持时间戳回听、Markdown 与 LaTeX 公式渲染、逐段编辑和版本历史。

### 课程资料 · 把分散的知识放在一起

<img src="docs/assets/readme/documents.png" alt="SonaLore PDF 资料库：课程课件、讲义、作业和识别结果" width="100%">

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
      下载、转写、精修与文档解析统一调度；支持任务恢复、失败重试及本地/远程推理。
    </td>
  </tr>
  <tr>
    <td valign="top">
      <h3>🔗 笔记与资料同步</h3>
      导出 Markdown，连接 IdeaShell（闪念贝壳）、发布至 SharingNotes，可选 Google Drive 备份。
    </td>
    <td valign="top">
      <h3>🔒 数据由你掌控</h3>
      本地存储、可配置的 AI 服务、按需加载的本地模型，以及可导出的日常资料备份。
    </td>
  </tr>
</table>

## 快速开始

**主服务：** macOS（Apple Silicon） · **远程推理节点：** Windows / Linux

安装 [uv](https://docs.astral.sh/uv/)，然后在任意检出目录从源码启动：

```bash
git clone https://github.com/liuhuayaxi/SonaLore.git
cd SonaLore
./start_sonalore.command
```

打开 **[http://127.0.0.1:8765](http://127.0.0.1:8765)**，即可进入工作台。也可以直接双击启动脚本。

应用默认将配置、模型和私有状态保存在检出目录中。资料库可在设置中选择；远程推理默认关闭，如需启用，请填写自己的网关地址。

启动器检查所需依赖。首次使用本地 ASR 时，按需准备模型：

```bash
.venv/bin/python -m sonalore_app.model_setup prepare
```

基础录音和本地语音转写不需要 AI API Key。在设置中配置文本 AI 服务即可启用精修、总结和课堂问答；文档识别所需的 MinerU 4 可通过 `scripts/install_mineru4.command` 安装。

<details>
<summary><b>停止服务、远程推理与高级配置</b></summary>

- 停止服务：`./stop_sonalore.command`。
- 工作台、课程回放与任务 API 共用 8765 端口。
- 在设置中选择本地 ASR 或可选 Windows / Linux 推理节点。远程节点不是完整的 Windows 桌面客户端。
- 本地 ASR 使用 MLX 和 Apple Silicon GPU，目前不支持 Apple Neural Engine 推理或自动说话人分离。
- AI 支持 OpenAI Responses 和 Chat Completions 兼容接口。详情见[智能课堂使用与恢复](docs/智能课堂-使用与恢复.md)。

从旧版升级时，先用旧版停止脚本关闭服务，保留原检出中的 `local-data/`、`app-settings.json`、`models/` 和录音目录，再用新脚本启动。如果移动了检出目录，请同步更新配置中指向该目录的绝对路径和启动快捷方式。新配置使用 `SONALORE_*` 和 `X-SonaLore-Client`；旧环境变量、请求头和课程资料元数据仍可读取。浏览器在同一个服务地址上会保留原来的草稿和偏好。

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
| PDF 解析和课程资料 | [课程资料库](docs/课程资料库设计与使用.md) |
| 雨课堂习题 | [题库同步](docs/雨课堂题库.md) |
| SmartClass 回放 | [回放跳转](docs/SmartClass油猴回放跳转.md) |
| 图文笔记和远程节点 | [操作与部署](docs/ILLUSTRATED_NOTES_AND_WINDOWS.md) |
| 后台任务与恢复 | [任务中心](docs/TASK_CENTER.md) |
| 云端备份 | [Google Drive 备份](docs/google-drive-backup.md) |

<details>
<summary><b>开发者：目录结构与回归测试</b></summary>

```text
SonaLore/
├── app.py             # 应用入口与任务编排
├── sonalore_app/      # ASR、AI、知识检索与数据管理
├── ai-infer-node/     # 远程推理节点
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
.venv/bin/python -m unittest discover -s ai-infer-node/tests -v
```

浏览器验收见[测试文档](tests/browser/README.md)，持续集成见 [GitHub Actions](https://github.com/liuhuayaxi/SonaLore/actions/workflows/tests.yml)。

</details>

## 隐私与数据

本地优先不等于全部功能离线。启用外部 AI、远程推理、教学平台或第三方同步时，对应资料会按配置发送到目标服务。请谨慎配置访问凭证、API Key 和备份权限，勿公开分享包含凭证的备份文件。

## 致谢

感谢 [Qwen3-ASR](https://github.com/QwenLM/Qwen3-ASR)、[MLX](https://github.com/ml-explore/mlx)、[MinerU](https://github.com/opendatalab/MinerU) 等项目提供的技术基础。各模型、依赖及第三方服务遵循各自的许可和使用条款。

---

<div align="center">

<strong>SonaLore · 让声音成为知识。</strong>

欢迎通过 [Issues](https://github.com/liuhuayaxi/SonaLore/issues) 反馈问题或提出功能建议。

</div>
