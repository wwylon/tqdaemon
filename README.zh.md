# tqdaemon

[English](README.md) | [Polski](README.pl.md) | [中文](README.zh.md) | [العربية](README.ar.md)

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![CI](https://github.com/wwylon/tqdaemon/actions/workflows/checks.yml/badge.svg?branch=main&event=push)](https://github.com/wwylon/tqdaemon/actions/workflows/checks.yml)
[![PyPI](https://img.shields.io/pypi/v/tqdaemon)](https://pypi.org/project/tqdaemon/)
[![Latest tag](https://img.shields.io/github/v/tag/wwylon/tqdaemon?label=version)](https://github.com/wwylon/tqdaemon/tags)
[![tqdaemon MCP server](https://glama.ai/mcp/servers/wwylon/tqdaemon/badges/score.svg)](https://glama.ai/mcp/servers/wwylon/tqdaemon)

**你的编程代理同时启动了 40 分钟的构建、测试套件和一次训练。** tqdaemon 在你自己的电脑上让它们排队，
有空余资源时逐个启动，完成后通知代理。

![tqdaemon 网页：构建和测试正在运行，GPU 任务在等待显存](https://raw.githubusercontent.com/wwylon/tqdaemon/main/docs/assets/demo.gif)

免费开源，支持 Windows 和 Linux，无需账号。 **[tqdaemon.dev](https://tqdaemon.dev/)** · [指南（英文）](https://tqdaemon.dev/guides/) ·
[与 cron、Celery、Slurm 等的对比（英文）](docs/comparison.md)

## 一分钟跑起第一个任务

```bash
uv tool install tqdaemon          # pipx install tqdaemon
cd path/to/your/project
tq init                           # 把当前文件夹注册为项目
tq start                          # 启动 daemon；网页：http://127.0.0.1:8765
```

**配合编程代理。** Claude Code：

```bash
claude mcp add tqdaemon --scope user -- tq mcp
```

然后让它把耗时的构建和测试放进队列。其他代理：[docs/mcp.md](docs/mcp.md)。

**命令行：**

```bash
tq run --ram 8 --vram 4 -- python train.py
tq why <project>/<task>           # 它在等什么？
```

## 你能得到什么

### 任务会等待，而不是崩溃

只有所需的 CPU、内存和显存都空闲时，任务才会启动。否则你能看到它在等什么。

![任务会等待，而不是崩溃](https://raw.githubusercontent.com/wwylon/tqdaemon/main/docs/assets/screens/why.png)

### 知道什么时候能完成

所有项目在同一条时间线上，并显示预计安排。

![知道什么时候能完成](https://raw.githubusercontent.com/wwylon/tqdaemon/main/docs/assets/screens/timeline.png)

[全部功能（英文）](docs/features.md)

## 适合你吗？

**适合：** 耗时任务、GPU 任务或编程代理共用一台电脑。

**不适合：** 需要网页应用内部的任务队列、集群调度器或 CI。

## 文档

| 对象 | 入口 |
|------|------|
| 人类 | [docs/README.md](docs/README.md) · [Quickstart](docs/operators/quickstart.md) · [Web UI](docs/operators/web-ui.md) · [CLI](docs/operators/cli.md) |
| 代理 | [AGENTS.md](AGENTS.md) · [MCP](docs/mcp.md) · [Cookbook](docs/agents/task-script-cookbook.md) · [llms.txt](llms.txt) |

**进阶：** [Security](docs/security.md) · [Task standards](docs/task_standards.md) · [Scheduler](docs/scheduler.md) · [Workers](docs/WORKER_SETUP.md)

## 隐私

tqdaemon 不向外发送任何数据，可离线使用。详见 [docs/security.md](docs/security.md#privacy--telemetry)。

## 许可

MIT — [LICENSE](LICENSE) · [Changelog](CHANGELOG.md)
