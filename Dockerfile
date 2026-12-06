# 医疗 AI 智能导诊与用药助手 · API 镜像
FROM node:20-slim AS web
WORKDIR /web
COPY frontend/package*.json ./
RUN npm install --registry=https://registry.npmmirror.com
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim

WORKDIR /app

# 系统依赖（py2neo / sentence-transformers 需要）
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt requirements-api.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir -r requirements-api.txt

COPY . .
# 前端构建产物由 API 直接托管（Vue3 版页面）
COPY --from=web /web/dist ./frontend/dist

EXPOSE 8002

CMD ["python", "-m", "uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8002"]
