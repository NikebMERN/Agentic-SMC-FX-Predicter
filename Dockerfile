FROM python:3.12-slim AS admin-build
WORKDIR /build
RUN apt-get update && apt-get install -y --no-install-recommends nodejs npm && rm -rf /var/lib/apt/lists/*
COPY admin-frontend/package.json admin-frontend/
COPY admin-frontend/package-lock.json admin-frontend/
RUN cd admin-frontend && npm ci
COPY admin-frontend/ admin-frontend/
RUN cd admin-frontend && npm run build

FROM python:3.12-slim AS smc-build
WORKDIR /build
RUN apt-get update && apt-get install -y --no-install-recommends nodejs npm && rm -rf /var/lib/apt/lists/*
COPY smc-frontend/package.json smc-frontend/
COPY smc-frontend/package-lock.json smc-frontend/
RUN cd smc-frontend && npm ci
COPY smc-frontend/ smc-frontend/
RUN cd smc-frontend && npm run build

FROM python:3.12-slim

WORKDIR /app

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_ROOT_USER_ACTION=ignore

# LightGBM needs the OpenMP runtime, which the slim image does not include
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
# Fail the build when a library cannot load or a model type cannot train
RUN pip check && python scripts/check_libraries.py
COPY --from=admin-build /build/static/admin /app/static/admin
COPY --from=smc-build /build/static/app /app/static/app

# Non-root runtime user
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin appuser \
    && mkdir -p /app/model /app/data /app/logs \
    && chown -R appuser:appuser /app/model /app/data /app/logs \
    && chmod -R u+rwX /app/model /app/data /app/logs

ENV MODEL_ARTIFACT_DIR=/app/model \
    PYTHONUNBUFFERED=1

USER appuser

EXPOSE 5000

CMD ["gunicorn", "--config", "deploy/gunicorn.conf.py", "app:app"]
