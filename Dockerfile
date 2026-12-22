FROM python:3.13-slim
WORKDIR /app
COPY pyproject.toml ./
COPY dozorny ./dozorny
RUN pip install --no-cache-dir -e ".[dev]"
COPY tests ./tests
RUN useradd -u 10001 dozorny && mkdir -p /app/reports && chown -R dozorny /app
USER dozorny
EXPOSE 8080
CMD ["python", "-m", "dozorny"]
