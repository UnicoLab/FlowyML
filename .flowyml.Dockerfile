FROM python:3.11-slim
WORKDIR /app
RUN pip install poetry
COPY pyproject.toml poetry.lock* .
COPY runtime/pyproject.toml runtime/README.md runtime/LICENSE ./runtime/
COPY light/pyproject.toml light/README.md light/LICENSE ./light/
RUN poetry config virtualenvs.create false && poetry install --only main --no-root --no-directory --no-interaction --no-ansi
COPY . .
RUN poetry install --only main --no-interaction --no-ansi
