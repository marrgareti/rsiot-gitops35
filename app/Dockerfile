# syntax=docker/dockerfile:1

# --- Stage 1: зависимости ---
FROM python:3.12-alpine AS builder

WORKDIR /build
RUN apk add --no-cache gcc musl-dev libffi-dev
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

# --- Stage 2: финальный образ ---
FROM python:3.12-alpine

LABEL org.bstu.student.id="230231" \
      org.bstu.variant="35" \
      org.bstu.course="RSIOT"

COPY --from=builder /install /usr/local

WORKDIR /app
COPY src/ ./src/
ARG APP_VERSION=0.1.0
ENV APP_VERSION=$APP_VERSION

RUN adduser -D -u 10001 -H -s /sbin/nologin appuser \
    && chown -R 10001:10001 /app
USER 10001

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

EXPOSE 8115

HEALTHCHECK --interval=10s --timeout=3s --start-period=15s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8115/ready', timeout=2)"]

CMD ["uvicorn", "src.main:app", "--host", "0.0.0.0", "--port", "8115"]