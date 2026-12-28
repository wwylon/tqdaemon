# tqdaemon

[English](README.md) | [Polski](README.pl.md) | [中文](README.zh.md) | [العربية](README.ar.md)

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![CI](https://github.com/wwylon/tqdaemon/actions/workflows/checks.yml/badge.svg?branch=main&event=push)](https://github.com/wwylon/tqdaemon/actions/workflows/checks.yml)
[![PyPI](https://img.shields.io/pypi/v/tqdaemon)](https://pypi.org/project/tqdaemon/)
[![Latest tag](https://img.shields.io/github/v/tag/wwylon/tqdaemon?label=version)](https://github.com/wwylon/tqdaemon/tags)
[![tqdaemon MCP server](https://glama.ai/mcp/servers/wwylon/tqdaemon/badges/score.svg)](https://glama.ai/mcp/servers/wwylon/tqdaemon)

**Twój agent uruchamia naraz 40-minutową kompilację, testy i trening modelu.** tqdaemon ustawia je w kolejce na Twoim
komputerze, uruchamia każde zadanie, gdy jest na nie miejsce, i mówi agentowi, kiedy się skończy.

![Strona tqdaemon: kompilacja i testy trwają, zadania GPU czekają na pamięć](https://raw.githubusercontent.com/wwylon/tqdaemon/main/docs/assets/demo.gif)

Darmowy, otwarty kod, Windows i Linux, bez konta. **[tqdaemon.dev](https://tqdaemon.dev/)** · [Poradniki (po angielsku)](https://tqdaemon.dev/guides/) ·
[Porównanie z cron, Celery, Slurm i innymi (po angielsku)](docs/comparison.md)

## Pierwsze zadanie w minutę

```bash
uv tool install tqdaemon          # pipx install tqdaemon
cd path/to/your/project
tq init                           # rejestruje ten folder jako projekt
tq start                          # uruchamia daemona; strona: http://127.0.0.1:8765
```

**Z agentem.** Dla Claude Code:

```bash
claude mcp add tqdaemon --scope user -- tq mcp
```

Potem poproś go, żeby długie kompilacje i testy wstawiał do kolejki. Inne agenty: [docs/mcp.md](docs/mcp.md).

**Z wiersza poleceń:**

```bash
tq run --ram 8 --vram 4 -- python train.py
tq why <project>/<task>           # na co czeka?
```

## Co zyskujesz

### Zadania czekają, zamiast się wywalać

Zadanie startuje dopiero, gdy wolne są potrzebne mu procesor, pamięć i pamięć GPU. Jeśli nie są, widzisz, na co czeka.

![Zadania czekają, zamiast się wywalać](https://raw.githubusercontent.com/wwylon/tqdaemon/main/docs/assets/screens/why.png)

### Wiesz, kiedy się skończy

Wszystkie projekty na jednej osi czasu, z przewidywanym planem.

![Wiesz, kiedy się skończy](https://raw.githubusercontent.com/wwylon/tqdaemon/main/docs/assets/screens/timeline.png)

[Wszystkie funkcje (po angielsku)](docs/features.md)

## Czy to dla Ciebie?

**Tak,** jeśli długie zadania, zadania GPU albo agenty dzielą jeden komputer.

**Nie,** jeśli potrzebujesz kolejki wewnątrz aplikacji webowej, planisty dla klastra albo CI.

## Dokumentacja

| Dla | Start |
|-----|--------|
| Ludzie | [docs/README.md](docs/README.md) · [Quickstart](docs/operators/quickstart.md) · [Web UI](docs/operators/web-ui.md) · [CLI](docs/operators/cli.md) |
| Agenci | [AGENTS.md](AGENTS.md) · [MCP](docs/mcp.md) · [Cookbook](docs/agents/task-script-cookbook.md) · [llms.txt](llms.txt) |

**Zaawansowane:** [Security](docs/security.md) · [Task standards](docs/task_standards.md) · [Scheduler](docs/scheduler.md) · [Workers](docs/WORKER_SETUP.md)

## Prywatność

tqdaemon niczego nie wysyła i działa bez internetu. Szczegóły: [docs/security.md](docs/security.md#privacy--telemetry).

## Licencja

MIT — [LICENSE](LICENSE) · [Changelog](CHANGELOG.md)
