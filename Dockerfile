FROM python:3.14-slim AS build
ENV POETRY_VERSION=2.5.2 \
    POETRY_VIRTUALENVS_IN_PROJECT=true \
    POETRY_NO_INTERACTION=1
WORKDIR /app
RUN pip install --no-cache-dir "poetry==${POETRY_VERSION}"
COPY pyproject.toml poetry.lock README.md ./
RUN poetry sync --only main --no-root

FROM python:3.14-slim
ENV PATH="/app/.venv/bin:${PATH}" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
RUN useradd --system --uid 10001 --user-group api \
    && install -d -o api -g api -m 0700 /data
COPY --from=build /app/.venv /app/.venv
COPY buymeapie_api/ /app/buymeapie_api/
USER api
EXPOSE 8000
CMD ["uvicorn", "buymeapie_api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
