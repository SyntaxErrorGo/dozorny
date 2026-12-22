FROM python:3.13-slim AS base
WORKDIR /app
COPY pyproject.toml README.md ./
COPY dozorny ./dozorny

# Образ для проверок: линтер, типы, правило импортов, тесты.
FROM base AS dev
RUN pip install --no-cache-dir -e ".[dev]"
COPY tests ./tests
COPY config.example.yaml ./
ENV RUFF_CACHE_DIR=/tmp/ruff MYPY_CACHE_DIR=/tmp/mypy
CMD ["sh", "-c", "ruff check . && ruff format --check . && mypy && lint-imports && pytest -q -p no:cacheprovider"]

# Рабочий образ: только сервис, без инструментов разработки, не от root.
FROM base AS runtime
RUN pip install --no-cache-dir . && rm -rf dozorny build ./*.egg-info \
    && useradd -u 10001 dozorny && mkdir -p /app/reports && chown dozorny /app/reports
USER dozorny
EXPOSE 8080
ENTRYPOINT ["dozorny"]
CMD ["serve"]
