.PHONY: check check-clean fmt up down zabbix model record eval

DEV = docker run --rm -u $$(id -u):$$(id -g) -v $(CURDIR):/app dozorny-dev

dev-image:
	docker build -q --target dev -t dozorny-dev .

check: dev-image  ## всё, что проверяет CI
	docker run --rm dozorny-dev

check-clean:  ## то же, но только на файлах, которые попадут в git: так проект увидит CI
	git ls-files -co --exclude-standard -z | tar --null -T - -c | docker build -q --target dev -t dozorny-dev-clean -
	docker run --rm dozorny-dev-clean

fmt: dev-image  ## отформатировать код и поправить то, что линтер умеет сам
	$(DEV) sh -c "ruff format . && ruff check --fix ."

up:  ## поднять стенд
	cd stand && docker compose up -d --build

down:
	cd stand && docker compose down

zabbix:  ## поднять Zabbix на стенде и настроить его, нужно около 600 МБ памяти
	cd stand && docker compose --profile zabbix up -d zabbix-db zabbix-server zabbix-web
	cd stand && docker compose run --rm --no-deps --user $$(id -u):$$(id -g) \
		-v $$PWD:/stand -v $$PWD/../deploy/zabbix:/mediatype:ro --entrypoint python dozorny /stand/zabbix/setup.py
	cd stand && docker compose up -d dozorny

model:  ## скачать модель в стенд
	cd stand && docker compose exec ollama ollama pull qwen2.5:3b

record:  ## записать данные всех сценариев со стенда (долго, около шести минут на сценарий)
	./evals/record.sh

eval:  ## прогнать записанные сценарии через модель и посчитать точность
	cd stand && docker compose up -d --no-deps ollama dozorny && docker compose exec -T dozorny dozorny eval /app/evals/scenarios --times 3
