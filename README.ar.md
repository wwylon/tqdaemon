# tqdaemon

[English](README.md) | [Polski](README.pl.md) | [中文](README.zh.md) | [العربية](README.ar.md)

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![CI](https://github.com/wwylon/tqdaemon/actions/workflows/checks.yml/badge.svg?branch=main&event=push)](https://github.com/wwylon/tqdaemon/actions/workflows/checks.yml)
[![PyPI](https://img.shields.io/pypi/v/tqdaemon)](https://pypi.org/project/tqdaemon/)
[![Latest tag](https://img.shields.io/github/v/tag/wwylon/tqdaemon?label=version)](https://github.com/wwylon/tqdaemon/tags)
[![tqdaemon MCP server](https://glama.ai/mcp/servers/wwylon/tqdaemon/badges/score.svg)](https://glama.ai/mcp/servers/wwylon/tqdaemon)

**يشغّل وكيل البرمجة لديك بناءً مدته 40 دقيقة ومجموعة اختبارات وتدريب نموذج في وقت واحد.** يضعها tqdaemon في طابور على
حاسوبك، ويبدأ كل مهمة عندما تتوفر لها الموارد، ويخبر الوكيل عند انتهائها.

![صفحة tqdaemon: البناء والاختبارات قيد التشغيل ومهام GPU تنتظر الذاكرة](https://raw.githubusercontent.com/wwylon/tqdaemon/main/docs/assets/demo.gif)

مجاني ومفتوح المصدر، يعمل على Windows وLinux، وبلا حساب. **[tqdaemon.dev](https://tqdaemon.dev/)** · [أدلة (بالإنجليزية)](https://tqdaemon.dev/guides/) ·
[مقارنة مع cron وCelery وSlurm وغيرها (بالإنجليزية)](docs/comparison.md)

## أول مهمة في دقيقة

```bash
uv tool install tqdaemon          # pipx install tqdaemon
cd path/to/your/project
tq init                           # يسجّل هذا المجلد كمشروع
tq start                          # يشغّل daemon؛ الصفحة: http://127.0.0.1:8765
```

**مع وكيل برمجة.** لـ Claude Code:

```bash
claude mcp add tqdaemon --scope user -- tq mcp
```

ثم اطلب منه وضع عمليات البناء والاختبارات الطويلة في الطابور. وكلاء آخرون: [docs/mcp.md](docs/mcp.md).

**من سطر الأوامر:**

```bash
tq run --ram 8 --vram 4 -- python train.py
tq why <project>/<task>           # ماذا تنتظر؟
```

## ما الذي تحصل عليه

### المهام تنتظر بدل أن تنهار

لا تبدأ المهمة إلا عندما يتوفر لها المعالج والذاكرة وذاكرة GPU. وإن لم تتوفر، ترى ما الذي تنتظره.

![المهام تنتظر بدل أن تنهار](https://raw.githubusercontent.com/wwylon/tqdaemon/main/docs/assets/screens/why.png)

### تعرف متى تنتهي

كل المشاريع على خط زمني واحد مع الخطة المتوقعة.

![تعرف متى تنتهي](https://raw.githubusercontent.com/wwylon/tqdaemon/main/docs/assets/screens/timeline.png)

[كل الميزات (بالإنجليزية)](docs/features.md)

## هل يناسبك؟

**نعم،** إذا كانت المهام الطويلة أو مهام GPU أو وكلاء البرمجة تتشارك حاسوباً واحداً.

**لا،** إذا كنت تحتاج طابور مهام داخل تطبيق ويب، أو مجدولاً لعنقود حواسيب، أو CI.

## التوثيق

| الجمهور | ابدأ من |
|---------|---------|
| بشر | [docs/README.md](docs/README.md) · [Quickstart](docs/operators/quickstart.md) · [Web UI](docs/operators/web-ui.md) · [CLI](docs/operators/cli.md) |
| وكلاء | [AGENTS.md](AGENTS.md) · [MCP](docs/mcp.md) · [Cookbook](docs/agents/task-script-cookbook.md) · [llms.txt](llms.txt) |

**متقدم:** [Security](docs/security.md) · [Task standards](docs/task_standards.md) · [Scheduler](docs/scheduler.md) · [Workers](docs/WORKER_SETUP.md)

## الخصوصية

لا يرسل tqdaemon أي شيء إلى الخارج ويعمل دون إنترنت. التفاصيل: [docs/security.md](docs/security.md#privacy--telemetry).

## الرخصة

MIT — [LICENSE](LICENSE) · [Changelog](CHANGELOG.md)
