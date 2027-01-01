<p align="center"><img src="assets/logo.svg" width="96" alt="dozorny"></p>

<h1 align="center">dozorny</h1>

<p align="center">
First-line on-call for your alerts.<br>
It gathers the data around an alert, names the likely cause and shows what that conclusion rests on.
</p>

<p align="center"><a href="README.md">Русский</a></p>

![Investigation page: the cause, the log line it rests on, and who took it](assets/ui/investigation.png)

An alert fires at night. The engineer on call opens Grafana, then the logs, then checks what was deployed, and eventually finds that a database of a neighbouring service is down. dozorny walks the same path on its own and sends a write-up in about half a minute: what broke, which log line proves it, and what to check by hand.

The interface and the write-ups are in Russian. The documentation in `guides/` is in Russian as well.

## How it works

```mermaid
flowchart LR
    A["Alert<br>Alertmanager, Zabbix,<br>Prometheus, Docker"] --> B["Collect<br>metrics, logs, events,<br>neighbours, changes"]
    B --> C["Reduce<br>and mask secrets"]
    C --> D["Model<br>conclusion with quotes"]
    D --> E["Code verifies<br>the quotes"]
    E --> F["Write-up<br>Telegram, Slack,<br>email, web UI"]
```

**Code does the thinking, the model only words the conclusion.** Plain code collects and reduces metrics, logs and events. The same code notices that a neighbour is down or that an image changed right before the alert. The model gets a digest of about 1,500 tokens, so a small local model on a CPU is enough.

**The model is not trusted.** Every claim has to come with a verbatim quote, and code looks that quote up in the collected data. If it is not there, the claim is struck through and confidence is lowered. The model does not invent commands: it picks checks from a list written by a human.

**One address to install.** The address of Prometheus is enough. dozorny finds services, alerts, metric queries and the system map by itself. Kubernetes is optional, and no data leaves your network.

## In numbers

| | |
|---|---|
| Alert to write-up | 15–40 seconds on a laptop CPU, no GPU |
| Default model | 3B parameters, 2.4 GB of memory. Any model behind an OpenAI-compatible API works |
| The service itself | one container, about 50 MB of memory, SQLite in a single file |
| Prompt size | 1,100–1,900 tokens instead of thousands of log lines |
| Accuracy on reproducible failures | 23 correct out of 30 with the 3B model. A 7B model scored 24 out of 24 on eight of them |
| Tests | 250, plus strict typing and import rules on every commit |

Accuracy was measured on 15 reproducible failures: the fault is injected on purpose into a demo system running real Postgres, Prometheus and logs. Most scenarios are about one service and its database, so the numbers will differ on another system. All numbers and caveats are in [evals/RESULTS.md](evals/RESULTS.md) (in Russian).

## What it connects to

| | |
|---|---|
| Alerts come from | Alertmanager webhook, Zabbix. It can also poll Prometheus and watch Docker containers on its own |
| Data comes from | Prometheus and compatible, Loki, OpenSearch and Elasticsearch, Kubernetes, Docker, Zabbix |
| Neighbours it understands | Postgres, Redis, Kafka, RabbitMQ and blackbox probes, through their standard exporters |
| Write-ups go to | Telegram with a "Взял" ("I have it") button, Slack, Mattermost, email, a webhook, a file |
| Model | local through Ollama, or any hosted one |

Every source is read-only. dozorny restarts nothing and changes nothing.

## Try it

A demo stand on one machine: a shop with a database, Prometheus, logs, a local model and dozorny. You need Docker and about 6 GB of free memory.

```bash
git clone https://github.com/SyntaxErrorGo/dozorny.git && cd dozorny
```

```bash
make up && make model
```

Break the database, then open the write-up at http://localhost:18080 a minute or so later:

```bash
evals/scenarios/db-down/break.sh
```

## Status

Version 0.1. dozorny works: it installs in minutes, takes alerts and sends write-ups. It is usable today and under active development. The config format and the API may change before 1.0.

A small model makes mistakes: quote verification catches invented facts, but not a wrong conclusion drawn from real ones. The write-up is a hint for the engineer on call, not a decision.

## License

Apache-2.0, see [LICENSE](LICENSE).
