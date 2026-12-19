FROM python:3.13-slim AS build
WORKDIR /src
COPY pyproject.toml README.md ./
COPY src src
RUN pip install --no-cache-dir --prefix=/install .

FROM python:3.13-slim
RUN useradd --system --uid 10001 app
WORKDIR /app
COPY --from=build /install /usr/local
COPY alembic.ini ./
COPY migrations migrations
USER app
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s CMD ["python", "-c", "import urllib.request as r; r.urlopen('http://127.0.0.1:8000/health/live', timeout=2)"]
# One line per request is already written as JSON, so uvicorn's own log is off.
CMD ["uvicorn", "--factory", "pix_charge.app:create_app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
