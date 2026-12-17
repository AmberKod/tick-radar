FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml constraints.txt ./
COPY src ./src
COPY alembic.ini ./
COPY migrations ./migrations
RUN pip install --no-cache-dir -c constraints.txt . && useradd --create-home app \
    && mkdir -p /var/lib/tick-radar-keys \
    && chown app:app /var/lib/tick-radar-keys \
    && chmod 700 /var/lib/tick-radar-keys
VOLUME ["/var/lib/tick-radar-keys"]
USER app
EXPOSE 8000
CMD ["uvicorn", "cross_market.apps.api.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
