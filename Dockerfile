# syntax=docker/dockerfile:1

# 复制官方 Docker CLI，用于通过挂载的 /var/run/docker.sock 重启 natfrp 启动器容器
FROM docker:28-cli AS docker-cli

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app \
    APP_HOST=0.0.0.0 \
    APP_PORT=5000 \
    APP_DEBUG=0 \
    APP_DB_PATH=/data/app.db

WORKDIR /app

# natfrp 启动器同步：通过挂载的 Docker socket 调用容器内的 docker CLI
COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker

# 先安装依赖，充分利用 Docker 层缓存
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt "gunicorn>=23,<24"

# 默认非 root 运行（不启用启动器同步时推荐）；/data 用于持久化 SQLite 数据库。
# 启用启动器同步时需能访问挂载的 docker.sock 与 config.json，docker-compose.yml 中会以 root 运行。
RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app --no-create-home --home-dir /app --shell /usr/sbin/nologin app \
    && install -d -o 10001 -g 10001 /data

COPY --chown=10001:10001 app.py ./
COPY --chown=10001:10001 natfrp_lucky ./natfrp_lucky

USER 10001:10001

VOLUME ["/data"]
EXPOSE 5000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('APP_PORT', '5000') + '/api/health', timeout=3)"

# 单 worker + 多线程：同步引擎使用进程内 RLock，SQLite 使用独立短连接
CMD ["sh", "-c", "exec gunicorn --bind ${APP_HOST:-0.0.0.0}:${APP_PORT:-5000} --workers 1 --worker-class gthread --threads 8 --timeout 120 --access-logfile - --error-logfile - app:app"]
