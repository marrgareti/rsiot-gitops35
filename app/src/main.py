import os
import json
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
import redis.asyncio as redis

# --- Конфигурация только из ENV ---
PORT = int(os.getenv("PORT", "8115"))
REDIS_URL = os.getenv("REDIS_URL", "redis://cache:6379/0")
STU_ID = os.getenv("STU_ID", "unknown")
STU_VARIANT = os.getenv("STU_VARIANT", "35")
THRESHOLD = float(os.getenv("ALERT_THRESHOLD_C", "60"))  # порог температуры из варианта

# Префикс ключей Redis строго по требованиям
KEY_PREFIX = f"stu:{STU_ID}:v{STU_VARIANT}:"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
log = logging.getLogger("smarthome")


class ReadingIn(BaseModel):
    device_id: str = Field(..., min_length=1, max_length=64)
    temperature: float
    timestamp: Optional[str] = None


class AlertOut(BaseModel):
    id: str
    device_id: str
    temperature: float
    threshold: float
    created_at: str
    message: str


redis_client: Optional[redis.Redis] = None


async def get_redis() -> redis.Redis:
    """Ленивое подключение + повторные попытки (частичный отказ)."""
    global redis_client
    if redis_client is not None:
        try:
            await redis_client.ping()
            return redis_client
        except Exception:
            try:
                await redis_client.aclose()
            except Exception:
                pass
            redis_client = None

    for attempt in range(1, 6):
        try:
            client = redis.from_url(REDIS_URL, decode_responses=True, password=os.environ["DB_PASSWORD"], socket_timeout=1, socket_connect_timeout=1)
            await client.ping()
            redis_client = client
            log.info("Redis connected (attempt %d)", attempt)
            return redis_client
        except Exception as e:
            log.warning("Redis unavailable (attempt %d/5): %s", attempt, e)
            await asyncio_sleep(1.5 * attempt)
    raise ConnectionError("Redis is unavailable")


async def asyncio_sleep(sec: float):
    import asyncio
    await asyncio.sleep(sec)


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("=" * 60)
    log.info("SmartHome service starting")
    log.info("STU_ID=%s  STU_VARIANT=%s  PORT=%s", STU_ID, STU_VARIANT, PORT)
    log.info("ALERT_THRESHOLD_C=%s secret_present=%s", THRESHOLD, bool(os.getenv("DB_PASSWORD")))
    log.info("=" * 60)

    # Пытаемся подключиться, но не падаем, если Redis ещё не готов
    try:
        await get_redis()
    except Exception:
        log.warning("Redis not ready at startup — will retry on requests")

    yield

    # Graceful shutdown
    log.info("SIGTERM received — starting graceful shutdown")
    global redis_client
    if redis_client is not None:
        try:
            await redis_client.aclose()
            log.info("Redis connection closed")
        except Exception as e:
            log.warning("Error closing Redis: %s", e)
    log.info("Graceful shutdown complete")
    log.info("=" * 60)


app = FastAPI(
    title="SmartHome Reading/Alert Service",
    version="1.0.0",
    lifespan=lifespan,
)


@app.get("/")
async def version():
    return {"service": "rules", "release": "v1", "version": os.getenv("APP_VERSION", "dev")}


@app.get("/health/live")
async def live():
    return {"status": "alive"}


@app.get("/health/ready")
@app.get("/ready")
async def ready():
    """Health-эндпоинт варианта. 200 только если Redis доступен."""
    try:
        r = await get_redis()
        await r.ping()
        return {"status": "ok", "stu_id": STU_ID, "variant": STU_VARIANT}
    except Exception:
        raise HTTPException(status_code=503, detail="dependency unavailable")


@app.post("/readings", status_code=201)
async def create_reading(body: ReadingIn):
    """POST /readings — сохраняет Reading, если temperature > 60 создаёт Alert."""
    try:
        r = await get_redis()
    except Exception:
        raise HTTPException(status_code=503, detail="dependency unavailable")

    now = datetime.now(timezone.utc).isoformat()
    ts = body.timestamp or now

    reading = {
        "device_id": body.device_id,
        "temperature": body.temperature,
        "timestamp": ts,
    }

    # Сохраняем Reading
    reading_key = f"{KEY_PREFIX}readings:{body.device_id}:{int(time.time() * 1000)}"
    await r.set(reading_key, json.dumps(reading), ex=86400 * 7)  # 7 дней

    # Список последних readings (для удобства)
    await r.lpush(f"{KEY_PREFIX}readings:list", reading_key)
    await r.ltrim(f"{KEY_PREFIX}readings:list", 0, 999)

    alert = None
    if body.temperature > THRESHOLD:
        alert_id = f"alert-{int(time.time() * 1000)}"
        alert = {
            "id": alert_id,
            "device_id": body.device_id,
            "temperature": body.temperature,
            "threshold": THRESHOLD,
            "created_at": now,
            "message": f"Temperature {body.temperature}°C exceeded threshold {THRESHOLD}°C",
        }
        alert_key = f"{KEY_PREFIX}alerts:{alert_id}"
        await r.set(alert_key, json.dumps(alert), ex=86400 * 30)
        await r.lpush(f"{KEY_PREFIX}alerts:list", alert_key)
        await r.ltrim(f"{KEY_PREFIX}alerts:list", 0, 499)
        log.info("ALERT created: %s (temp=%.1f)", alert_id, body.temperature)

    log.info("Reading accepted: device=%s temp=%.1f", body.device_id, body.temperature)

    return {
        "reading": reading,
        "alert_created": alert is not None,
        "alert": alert,
    }


@app.get("/alerts")
async def list_alerts(limit: int = 50):
    """GET /alerts — возвращает список Alert."""
    try:
        r = await get_redis()
    except Exception:
        raise HTTPException(status_code=503, detail="dependency unavailable")

    limit = max(1, min(limit, 200))
    keys = await r.lrange(f"{KEY_PREFIX}alerts:list", 0, limit - 1)

    alerts = []
    for key in keys:
        raw = await r.get(key)
        if raw:
            alerts.append(json.loads(raw))

    return {"count": len(alerts), "alerts": alerts}


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    log.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": "internal server error"})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="info") 
