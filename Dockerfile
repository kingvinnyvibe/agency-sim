FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    AGENCY_DATA_DIR=/data/app AGENCY_SECRETS_DIR=/data/secrets AGENCY_AGENTS_FILE=/data/agents.yaml \
    AGENCY_REQUIRE_PASSWORD=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY static ./static
COPY agents.yaml ./
RUN useradd --create-home agency && mkdir -p /data && chown agency /data
USER agency
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
