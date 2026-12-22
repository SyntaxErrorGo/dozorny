.PHONY: check fmt up down model break-db fix-db

DEV = docker run --rm -u $$(id -u):$$(id -g) -v $(CURDIR):/app dozorny-dev

dev-image:
	docker build -q --target dev -t dozorny-dev .

check: dev-image  ## всё, что проверяет CI
	docker run --rm dozorny-dev

fmt: dev-image  ## отформатировать код и поправить то, что линтер умеет сам
	$(DEV) sh -c "ruff format . && ruff check --fix ."

up:  ## поднять стенд
	cd stand && docker compose up -d --build

down:
	cd stand && docker compose down

model:  ## скачать модель в стенд
	cd stand && docker compose exec ollama ollama pull qwen2.5:3b

break-db:  ## сценарий: база упала
	./stand/scenarios/db-down.sh

fix-db:
	cd stand && docker compose start db
