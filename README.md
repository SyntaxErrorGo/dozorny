<p align="center"><img src="assets/logo.svg" width="96" alt="dozorny"></p>

<h1 align="center">dozorny</h1>

<p align="center"><b>Дежурный первой линии для алертов.</b><br>
Сам собирает данные вокруг алерта, называет вероятную причину<br>и показывает строку из логов, на которую она опирается.</p>

<p align="center">
<a href="https://github.com/SyntaxErrorGo/dozorny/actions/workflows/ci.yml"><img src="https://github.com/SyntaxErrorGo/dozorny/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
<img src="https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white" alt="Python 3.11+">
<img src="https://img.shields.io/badge/тестов-250-2ea44f" alt="250 тестов">
<img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="Apache-2.0">
</p>

<p align="center">
<a href="#попробовать">Попробовать</a> ·
<a href="#как-это-работает">Как это работает</a> ·
<a href="#что-подключается">Интеграции</a> ·
<a href="#документация">Документация</a> ·
<a href="README.en.md">English</a>
</p>

<p align="center"><img src="assets/ui/investigation.png" alt="Страница разбора: причина, строка из логов, на которую она опирается, и кто взял расследование" width="100%"></p>

Ночью сработал алерт. Дежурный открывает Grafana, потом логи, потом смотрит, что выкатывали, и не сразу понимает, что упала база у соседнего сервиса. dozorny проходит тот же путь сам и за полминуты присылает разбор.

## Что умеет

- **Находит причину сам.** По алерту собирает метрики, логи и события, смотрит на соседние сервисы и на то, что менялось перед алертом.
- **Доказывает вывод.** Каждое утверждение подкреплено цитатой из данных, и цитату проверяет код, а не модель.
- **Работает на маленькой локальной модели.** Хватает 3 млрд параметров на процессоре. Данные наружу не уходят.
- **Ставится по одному адресу.** Достаточно адреса Prometheus: сервисы, алерты и карту системы он находит сам.
- **Доводит до человека.** Разбор приходит в Telegram с кнопкой «Взял». Никто не взял: напомнит и позовёт старших.

## Как это работает

<p align="center"><img src="assets/how-it-works.png" alt="Схема: алерт приходит в dozorny, он собирает данные, сжимает, спрашивает модель, проверяет её цитаты и отправляет разбор" width="100%"></p>

Главное решение проекта: **думает код, модель только формулирует**. Код собирает и сжимает данные, сам замечает упавшего соседа и смену образа перед алертом. Модели достаётся выжимка на полторы тысячи токенов вместо тысяч строк логов, а её ответ код проверяет по цитатам. Команды для проверки она не сочиняет, а выбирает из списка, который написал человек.

Подробнее: [путь одного алерта](guides/how-it-works.md), [архитектура и правила проекта](ARCHITECTURE.md).

## В цифрах

<table>
<tr>
<td align="center" width="33%"><h3>15–40 с</h3>от алерта до разбора<br>на процессоре ноутбука</td>
<td align="center" width="33%"><h3>2,4 ГБ</h3>памяти нужно модели,<br>самому сервису 50 МБ</td>
<td align="center" width="33%"><h3>1 адрес</h3>нужен для запуска:<br>адрес Prometheus</td>
</tr>
<tr>
<td align="center"><h3>23 из 30</h3>верных разборов на модели<br>в 3 млрд параметров</td>
<td align="center"><h3>24 из 24</h3>на модели в 7 млрд,<br>на восьми сценариях</td>
<td align="center"><h3>250</h3>тестов, проверка типов<br>и правил на каждый коммит</td>
</tr>
</table>

Точность измерена на 15 воспроизводимых поломках: отказ вызывается намеренно на демо-системе с настоящими Postgres, Prometheus и логами. Почти все сценарии про один сервис и его базу, на другой системе цифры будут другими. Замеры, оговорки и неудачные попытки лежат в [evals/RESULTS.md](evals/RESULTS.md).

## Что подключается

Всё подключается только на чтение: dozorny ничего не перезапускает и не меняет.

**Откуда приходят алерты**

<table>
<tr><th width="210" align="left">Откуда</th><th width="80">Статус</th><th width="560" align="left">Как</th></tr>
<tr><td><img src="assets/icons/prometheus.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>Alertmanager</b></td><td align="center">✅</td><td>принимает алерты вебхуком, отдельным получателем</td></tr>
<tr><td><img src="assets/icons/zabbix.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>Zabbix</b></td><td align="center">✅</td><td>принимает проблемы через свой тип оповещения</td></tr>
<tr><td><img src="assets/icons/prometheus.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>Prometheus</b></td><td align="center">✅</td><td>забирает горящие алерты сам, вебхук настраивать не надо</td></tr>
<tr><td><img src="assets/icons/docker.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>Docker</b></td><td align="center">✅</td><td>сам замечает упавшие и зациклившиеся контейнеры</td></tr>
</table>

**Откуда берёт данные**

<table>
<tr><th width="210" align="left">Источник</th><th width="80">Статус</th><th width="560" align="left">Что dozorny с ним делает</th></tr>
<tr><td><img src="assets/icons/prometheus.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>Prometheus</b></td><td align="center">✅</td><td>метрики, правила алертов и сами алерты. Подходит всё совместимое: VictoriaMetrics, Mimir, Thanos</td></tr>
<tr><td><img src="assets/icons/grafana.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>Loki</b></td><td align="center">✅</td><td>логи: поток нужного сервиса находит сам</td></tr>
<tr><td><img src="assets/icons/opensearch.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>OpenSearch</b></td><td align="center">✅</td><td>логи, свёрнутые в шаблоны со счётчиками</td></tr>
<tr><td><img src="assets/icons/elasticsearch.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>Elasticsearch</b></td><td align="center">✅</td><td>то же, что OpenSearch: протокол один</td></tr>
<tr><td><img src="assets/icons/kubernetes.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>Kubernetes</b></td><td align="center">✅</td><td>события, состояние подов и узлов, карта сервисов</td></tr>
<tr><td><img src="assets/icons/docker.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>Docker</b></td><td align="center">✅</td><td>контейнеры, их состояние и связи между ними</td></tr>
<tr><td><img src="assets/icons/zabbix.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>Zabbix</b></td><td align="center">✅</td><td>проблемы, метрики триггера, хосты на карте</td></tr>
</table>

**Что знает о соседях сервиса.** При алерте dozorny по карте находит, от кого сервис зависит, и проверяет их тоже. Данные берутся из стандартных сборщиков метрик в Prometheus.

<table>
<tr><th width="210" align="left">Система</th><th width="80">Статус</th><th width="560" align="left">Что dozorny о ней видит</th></tr>
<tr><td><img src="assets/icons/postgresql.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>Postgres</b></td><td align="center">✅</td><td>кончились подключения, заблокирована таблица, висит долгая транзакция</td></tr>
<tr><td><img src="assets/icons/redis.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>Redis</b></td><td align="center">✅</td><td>кончается память, вытесняются ключи, отклоняются подключения</td></tr>
<tr><td><img src="assets/icons/apachekafka.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>Kafka</b></td><td align="center">✅</td><td>потребители отстают, у разделов не хватает копий</td></tr>
<tr><td><img src="assets/icons/rabbitmq.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>RabbitMQ</b></td><td align="center">✅</td><td>очередь растёт, сообщения не подтверждаются, тревога по памяти или диску</td></tr>
<tr><td><img src="assets/icons/globe.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>Сайт снаружи</b></td><td align="center">✅</td><td>недоступен, отвечает медленно, скоро кончится сертификат</td></tr>
</table>

**Куда шлёт разбор**

<table>
<tr><th width="210" align="left">Канал</th><th width="80">Статус</th><th width="560" align="left">Что приходит</th></tr>
<tr><td><img src="assets/icons/telegram.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>Telegram</b></td><td align="center">✅</td><td>разбор с кнопкой «Взял», напоминания, чат старших</td></tr>
<tr><td><img src="assets/icons/slack.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>Slack</b></td><td align="center">✅</td><td>разбор во входящий вебхук канала</td></tr>
<tr><td><img src="assets/icons/mattermost.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>Mattermost</b></td><td align="center">✅</td><td>разбор во входящий вебхук канала</td></tr>
<tr><td><img src="assets/icons/gmail.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>Почта</b></td><td align="center">✅</td><td>письмо через любой SMTP-сервер</td></tr>
<tr><td><img src="assets/icons/webhook.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>Свой вебхук</b></td><td align="center">✅</td><td>JSON с заголовком и текстом разбора, для своих систем</td></tr>
</table>

**Чем думает.** Любая модель с OpenAI-совместимым API: адрес, имя модели и ключ задаются тремя переменными окружения. Если поставщик не умеет строгую схему ответа, формат переключается настройкой `llm.structured`.

<table>
<tr><th width="210" align="left">Модель</th><th width="80">Статус</th><th width="560" align="left">Как подключается</th></tr>
<tr><td><img src="assets/icons/ollama.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>Ollama</b></td><td align="center">✅</td><td>локально, по умолчанию <code>qwen2.5:3b</code>. Данные не покидают машину</td></tr>
<tr><td><img src="assets/icons/openai.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>OpenAI</b></td><td align="center">✅</td><td>по ключу, адрес <code>https://api.openai.com/v1</code></td></tr>
<tr><td><img src="assets/icons/anthropic.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>Anthropic</b></td><td align="center">✅</td><td>по ключу, адрес <code>https://api.anthropic.com/v1/</code></td></tr>
<tr><td><img src="assets/icons/googlegemini.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>Gemini</b></td><td align="center">✅</td><td>по ключу, адрес <code>https://generativelanguage.googleapis.com/v1beta/openai/</code></td></tr>
<tr><td><img src="assets/icons/deepseek.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>DeepSeek</b></td><td align="center">✅</td><td>по ключу, адрес <code>https://api.deepseek.com</code>, формат ответа <code>json_object</code></td></tr>
<tr><td><img src="assets/icons/mistralai.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>Mistral</b></td><td align="center">✅</td><td>по ключу, адрес <code>https://api.mistral.ai/v1</code></td></tr>
<tr><td><img src="assets/icons/openrouter.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>OpenRouter</b></td><td align="center">✅</td><td>по ключу, адрес <code>https://openrouter.ai/api/v1</code>: сотни моделей одним ключом</td></tr>
<tr><td><img src="assets/icons/api.svg" width="18" height="18" align="absmiddle" alt="">&nbsp;&nbsp;<b>Свой сервер</b></td><td align="center">✅</td><td>vLLM, LM Studio, llama.cpp и всё остальное с OpenAI-совместимым API</td></tr>
</table>

## Как это выглядит

<table>
<tr>
<td width="50%"><img src="assets/ui/feed.png" alt="Лента расследований"><br><b>Лента.</b> Причина одной строкой, подтвердились ли цитаты, кто взял. Поиск и отбор.</td>
<td width="50%"><img src="assets/map.png" alt="Карта системы"><br><b>Карта системы.</b> dozorny строит её сам: кто к кому обращается и что сейчас работает.</td>
</tr>
<tr>
<td><img src="assets/ui/service.png" alt="Страница сервиса"><br><b>Сервис.</b> Его соседи, расследования по нему и что менялось за неделю.</td>
<td><img src="assets/invented-quotes.jpg" alt="Перечёркнутые цитаты"><br><b>Проверка цитат.</b> Модель привела то, чего в данных нет. Код это нашёл и перечеркнул.</td>
</tr>
</table>

## Попробовать

Демо-стенд на одной машине: магазин с базой, Prometheus, логи, локальная модель и сам dozorny. Нужен Docker и около 6 ГБ свободной памяти.

```bash
git clone https://github.com/SyntaxErrorGo/dozorny.git && cd dozorny
```

```bash
make up && make model
```

Сломать базу и через минуту-полторы открыть разбор на http://localhost:18080:

```bash
evals/scenarios/db-down/break.sh
```

Секрет для входа и остальные команды: [руководство по стенду](guides/stand.md). Подключить к своей системе: [по одному адресу](guides/quickstart.md) или [с конфигом и Helm-чартом](guides/install.md).

## Документация

| | |
|---|---|
| [Как это работает](guides/how-it-works.md) | путь алерта, пример разбора, что происходит при отказах |
| [Запуск по одному адресу](guides/quickstart.md) | без конфига: что dozorny находит сам |
| [Установка и настройка](guides/install.md) | конфиг, источники, плейбуки, Kubernetes, Zabbix |
| [Стенд](guides/stand.md) | попробовать на своей машине |
| [Один инцидент, а не пять алертов](guides/incidents.md) | склейка алертов одной поломки, память о прошлых случаях |
| [Веб-интерфейс](guides/interface.md) · [Каналы и кнопка «Взял»](guides/notifications.md) | что видит дежурный |
| [Точность](guides/accuracy.md) · [Ограничения](guides/limits.md) | как она считается и где dozorny ошибается |
| [Разработка](guides/development.md) · [ARCHITECTURE.md](ARCHITECTURE.md) | проверки, свой источник, правила проекта |

## Статус

Версия 0.1. dozorny работает: ставится за несколько минут, принимает алерты и присылает разборы. Им уже можно пользоваться, проект активно развивается.

Что стоит знать заранее:

- До версии 1.0 формат конфига и API могут меняться. Все изменения описаны в [CHANGELOG.md](CHANGELOG.md).
- Маленькая модель ошибается. Проверка цитат ловит выдуманные факты, но не ловит неверный вывод из настоящих. Разбор это подсказка дежурному, а не решение.
- Prometheus, Loki, OpenSearch, Zabbix, Kubernetes, Docker, Postgres, Telegram и Ollama обкатаны вживую. Redis, Kafka, RabbitMQ, Slack, Mattermost, почта и облачные модели пока покрыты автотестами.

Поставил у себя, и что-то пошло не так или, наоборот, помогло: напиши в [Issues](https://github.com/SyntaxErrorGo/dozorny/issues).

## Что дальше

- Улики и хронология событий от кода: что сломалось первым и что было после.
- Ответ без модели: главную улику dozorny называет сам, даже когда модель молчит.
- Один инцидент вместо потока повторов от сервиса, который падает по кругу.
- Алерты из Grafana Alerting и PagerDuty, ранбуки из папки, трейсы.
- Исправления через запрос в Git.

## Лицензия

Apache-2.0, текст в файле [LICENSE](LICENSE).
