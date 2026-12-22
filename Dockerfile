FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    DOWNLOAD_ROOT=/downloads \
    PORT=8500 \
    FORWARDED_ALLOW_IPS=127.0.0.1 \
    TZ=Asia/Shanghai

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 源码对所有人可读、目录可进入：以非 root 运行时目录 700 会导致 ImportError（实际部署踩过）
# 注意不能对目录用 --chmod=644（会把目录也设成 644，进去就失败），用 a+rX 只给目录加 x
COPY app ./app
COPY docker-entrypoint.py ./docker-entrypoint.py
RUN chmod -R a+rX ./app && chmod 0755 ./docker-entrypoint.py

VOLUME ["/data", "/downloads"]
EXPOSE 8500
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:${PORT:-8500}/healthz', timeout=3)"

# 入口负责 PUID/PGID 降权、端口与反代真实 IP 取值
CMD ["python", "/app/docker-entrypoint.py"]
