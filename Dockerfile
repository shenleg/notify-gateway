# 联网构建前端；运行镜像不携带 Node、开发工具或测试依赖。
FROM node:24-slim AS web
WORKDIR /web
COPY web/package*.json ./
RUN npm ci --no-fund --no-audit
COPY web/app app
COPY web/features features
COPY web/shared shared
RUN npm run build

FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 GATEWAY_HOME=/runtime GATEWAY_BUILTIN_ADAPTERS=/app/adapters
WORKDIR /app
COPY requirements.txt .
RUN pip install --disable-pip-version-check --no-cache-dir -r requirements.txt
COPY --from=web /web/dist web/dist
COPY web/index.html web/
COPY gateway gateway
COPY docs/adapters docs/adapters
COPY examples examples
COPY builtin-adapters adapters
EXPOSE 8080
# 容器健康状态代表可处理事件；存活单独查 /health/live，渠道错误不影响就绪。
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health/ready',timeout=3)"]
CMD ["python", "-m", "uvicorn", "gateway.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080", "--no-access-log"]
