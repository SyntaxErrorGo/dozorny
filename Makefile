.PHONY: check check-clean fmt up up-lite ui stop down zabbix auto prune model record eval

DEV = docker run --rm -u $$(id -u):$$(id -g) -v $(CURDIR):/app dozorny-dev

dev-image:
	docker build -q --target dev -t dozorny-dev .

check: dev-image  ## всё, что проверяет CI
	@docker run --rm dozorny-dev; rc=$$?; stand/prune.sh; exit $$rc

check-clean:  ## то же, но только на файлах, которые попадут в git: так проект увидит CI
	git ls-files -co --exclude-standard -z | tar --null -T - -c | docker build -q --target dev -t dozorny-dev-clean -
	@docker run --rm dozorny-dev-clean; rc=$$?; stand/prune.sh; exit $$rc

prune:  ## убрать старые сборки dozorny: без этого пересборки за день съедают гигабайты диска
	@stand/prune.sh

fmt: dev-image  ## отформатировать код и поправить то, что линтер умеет сам
	$(DEV) sh -c "ruff format . && ruff check --fix ."

# Сколько памяти занимает стенд, в мегабайтах. Перед запуском проверяется, что столько свободно и ещё 2 ГБ сверху.
# LITE: сервис, база, Prometheus, Alertmanager, хранилище логов и сам dozorny. MODEL: qwen2.5:3b в памяти.
LITE_MB = 1700
MODEL_MB = 2500
ZABBIX_MB = 400

up:  ## поднять стенд целиком, с моделью: нужно около 6 ГБ свободной памяти
	@stand/guard.sh $$(($(LITE_MB) + $(MODEL_MB))) "стенд с моделью"
	cd stand && docker compose up -d --build
	@stand/prune.sh

up-lite:  ## стенд без модели: отчёты приходят с собранными данными, но без вывода. Нужно около 4 ГБ
	@stand/guard.sh $(LITE_MB) "стенд без модели"
	cd stand && docker compose up -d --build db shop loadgen prometheus alertmanager opensearch fluent-bit dozorny
	@stand/prune.sh

ui:  ## только сам dozorny: посмотреть интерфейс и старые расследования, 50 МБ
	cd stand && docker compose up -d --no-deps dozorny

stop:  ## остановить стенд, ничего не удаляя: расследования, логи и модель останутся
	cd stand && docker compose --profile zabbix --profile auto stop

down:  ## остановить и удалить контейнеры стенда. Тома с базой расследований и моделью остаются
	cd stand && docker compose --profile zabbix down

auto:  ## добавить к стенду Loki и второй dozorny без конфига, только с адресами: http://localhost:18082
	@stand/guard.sh 700 "Loki и второй dozorny"
	cd stand && docker compose --profile auto up -d --build loki fluent-bit-loki docker-proxy dozorny-auto
	@stand/prune.sh

zabbix:  ## добавить к запущенному стенду Zabbix и настроить его
	@stand/guard.sh $(ZABBIX_MB) "Zabbix"
	cd stand && docker compose --profile zabbix up -d zabbix-db zabbix-server zabbix-web
	cd stand && docker compose run --rm --no-deps --user $$(id -u):$$(id -g) \
		-v $$PWD:/stand -v $$PWD/../deploy/zabbix:/mediatype:ro --entrypoint python dozorny /stand/zabbix/setup.py
	cd stand && docker compose up -d dozorny

model:  ## скачать модель в стенд
	cd stand && docker compose exec ollama ollama pull qwen2.5:3b

record:  ## записать данные всех сценариев со стенда (долго, около шести минут на сценарий)
	./evals/record.sh

eval:  ## прогнать записанные сценарии через модель и посчитать точность
	@stand/guard.sh $(MODEL_MB) "модель"
	cd stand && docker compose up -d --no-deps ollama dozorny && docker compose exec -T dozorny dozorny eval /app/evals/scenarios --times 3
