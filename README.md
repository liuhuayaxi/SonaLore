<p align="center">
  <img src="static/favicon.svg" width="96" height="96" alt="SonaLore logo">
</p>

<h1 align="center">SonaLore · 声知</h1>
<p align="center"><strong>From Sound to Knowledge.</strong></p>
<p align="center">从声音到知识，本地优先的 AI 知识工作台。</p>
<p align="center">Local-first AI workspace for transcription, intelligent notes, and course knowledge.</p>

---

SonaLore 将语音、课堂回放、课件和习题连接成一条完整的知识工作流。它不仅记录所听到的内容，还将逐字稿整理为可追溯的图文笔记，并将课程资料汇入持续积累的知识库。

项目最初名为 QwenASR，现使用独立品牌 SonaLore。Qwen3-ASR 仍是当前的语音识别后端之一，项目与模型本身并非同一个产品。

## 核心能力

| 模块 | 功能 |
| --- | --- |
| 实时语音工作台 | 麦克风实时转写、录音上传、暂停恢复、带时间戳的精修与中英互译 |
| 智能课堂 | 实时课堂提纲、上下文问答、课后图文笔记、原文定位与回听 |
| 课程工作区 | 按课程组织课堂记录、课件、术语、习题和复习资料；支持知识检索与分范围问答 |
| 文档理解 | 基于 MinerU 4 解析 PDF、课件、表格与公式，保留原页及逐页来源 |
| 教学平台接入 | 南邮 SmartClass 课程回放导入；雨课堂题库、作答与答案只读同步 |
| 笔记与资料同步 | Markdown 笔记、IdeaShell（闪念贝壳）同步、SharingNotes 发布、可选 Google Drive 备份 |
| 任务与恢复 | 下载、转写、精修、识别和笔记任务统一调度；保留检查点，支持暂停、恢复和重试 |

## 从录音到知识

```mermaid
flowchart LR
    A[录音 / 课堂回放] --> B[语音转写]
    B --> C[AI 精修与整理]
    D[课件 / PDF] --> E[文档解析]
    F[课堂习题] --> G[题库]
    C --> H[课程知识库]
    E --> H
    G --> H
    H --> I[图文笔记 / 课堂问答]
    I --> J[复习 / 同步 / 发布]
```

- **原始资料可追溯**：保存录音、原始识别文本与精修版本，笔记引用可跳转到对应的课堂片段或课件页。
- **本地优先**：录音与资料默认保存在本机，ASR 可在 Apple Silicon 上运行；也可配置远程 Windows/Linux 推理节点。
- **按需使用模型**：转写模型按需加载，空闲时卸载；AI 精修、总结、问答等功能可分别配置模型与接口。
- **面向持续学习**：同一门课程的课堂、课件、题库、笔记和知识索引持续增量更新。
- **可恢复的处理链路**：后台任务与阶段性成果落盘，不因刷新或关闭浏览器而丢失已经提交的处理进度。

## 快速开始

主服务以 macOS（Apple Silicon）为主要运行环境，通过浏览器使用；Windows/Linux 可作为可选远程推理节点。远程节点并不等同于完整的 Windows 桌面客户端。

### 1. 获取项目

```bash
git clone https://github.com/liuhuayaxi/SonaLore.git
cd SonaLore
```

### 2. 启动工作台

双击 `start_qwen_asr.command`，或在终端执行：

```bash
./start_qwen_asr.command
```

打开 <http://127.0.0.1:8765>。工作台、课程回放与任务 API 共用该端口。首次录音需要浏览器麦克风权限。启动器检查必要依赖；本地语音模型不会在每次启动时自动下载。

如果使用本地 ASR，按需准备模型（启动器完成 Python 环境准备后执行）：

```bash
.venv/bin/python -m qwen_asr_app.model_setup check
.venv/bin/python -m qwen_asr_app.model_setup prepare
```

停止服务：

```bash
./stop_qwen_asr.command
```

### 3. 配置 AI 与文档解析（可选）

在工作台的设置中选择本地或远程 ASR，分别配置精修、翻译、总结及课堂问答使用的 AI 接口。基础录音与本地 ASR 不依赖 AI API Key。

需要文档解析时，可运行 `scripts/install_mineru4.command` 准备 MinerU 4，再在设置中选择识别档位和本地/远程处理位置。

## 技术架构

| 层 | 实现 |
| --- | --- |
| 服务与任务编排 | Python、FastAPI、WebSocket |
| 工作台 | 浏览器原生 HTML、CSS、JavaScript |
| 本地语音识别 | MLX、Qwen3-ASR-1.7B BF16 |
| 远程推理 | 独立的 `ai-infer-node/` 节点 |
| 文档理解 | MinerU 4、逐页结构化结果、AI 友好 PDF |
| 知识检索 | 课程级增量索引，默认 Qwen3-Embedding-0.6B |
| 文本 AI | OpenAI Responses / Chat Completions 兼容接口，及可选 AGY CLI |
| 归档与笔记 | AAC、TXT、JSON、Markdown、版本历史 |

```text
SonaLore/
├── app.py                    # FastAPI 入口与任务编排
├── qwen_asr_app/              # 录音、ASR、AI、知识库及资料管理
├── ai-infer-node/            # 可选远程推理节点
├── static/                   # 工作台、页面组件与品牌图标
├── scripts/                  # 启动辅助、模型与维护工具
├── prompts/                  # AI 提示词
├── tests/                    # 隔离回归与浏览器验收
└── docs/                     # 使用说明与技术文档
```

## 使用指南

| 文档 | 内容 |
| --- | --- |
| [智能课堂使用与恢复](docs/智能课堂-使用与恢复.md) | 配置、模型、资料与恢复 |
| [课程资料库](docs/课程资料库设计与使用.md) | 课件识别、资料管理与知识检索 |
| [雨课堂题库](docs/雨课堂题库.md) | 账号登录、课程绑定与同步 |
| [SmartClass 回放跳转](docs/SmartClass油猴回放跳转.md) | 南邮课堂回放与浏览器脚本 |
| [图文笔记与远程节点](docs/ILLUSTRATED_NOTES_AND_WINDOWS.md) | 图文笔记及部署 |
| [任务中心](docs/TASK_CENTER.md) | 后台任务、错误及恢复 |
| [Google Drive 备份](docs/google-drive-backup.md) | 备份配置及范围 |
| [浏览器验收](tests/browser/README.md) | 开发与界面验证 |
| [历史技术参考](docs/legacy-workbench-reference.md) | 更名前的完整技术说明（历史快照） |

## 数据、隐私与更名兼容

SonaLore 默认将录音、转写、课程资料、笔记及配置保存在本机。本地优先并不意味着所有操作都离线：启用外部 AI 服务、远程推理、教学平台或同步功能时，对应资料将按配置发送至目标服务。请谨慎配置账号凭证、API Key 与备份权限；包含凭证的日常备份 ZIP 不应公开分享。

本次更名只改变对外品牌、仓库名称及可见界面标识，不迁移已有资料库或重置配置。为保持现有安装和自动化兼容，内部 Python 包 `qwen_asr_app`、`QWEN_ASR_*` 环境变量、旧启动脚本、HTTP 客户端标识与历史备份目录名称保持不变。

已有本地仓库可在保留未提交改动的前提下更新远程地址：

```bash
git remote set-url origin https://github.com/liuhuayaxi/SonaLore.git
```

当前语音后端不提供自动说话人分离；本地 MLX ASR 使用 Apple Silicon GPU，并非 Apple Neural Engine。

## 开发与验证

核心回归使用合成数据与隔离环境，不需要真实课堂账号、模型权重或外部 AI 服务。准备项目依赖后运行：

```bash
.venv/bin/python -m unittest discover -s tests -q
node --test tests/*.cjs
.venv/bin/python -m unittest discover -s ai-infer-node/tests -v
```

GitHub Actions 定义在 [tests.yml](.github/workflows/tests.yml)，覆盖 Python、Node、合成浏览器及 Linux 推理节点测试。浏览器测试的安装和运行步骤见[浏览器验收说明](tests/browser/README.md)。

## 技术致谢

SonaLore 使用 [Qwen3-ASR](https://github.com/QwenLM/Qwen3-ASR)、[MLX](https://github.com/ml-explore/mlx)、[MinerU](https://github.com/opendatalab/MinerU) 等项目的技术能力。模型、依赖和第三方服务均遵循其各自的许可及使用条款。

<p align="center"><strong>SonaLore</strong> · 让声音成为知识。</p>
