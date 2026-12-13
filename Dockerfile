# 第一阶段使用 npm 锁文件构建 React，最终容器只保留打包后的静态资源。
FROM node:24-bookworm-slim AS frontend
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# Linux ARM64 和 AMD64 使用相同构建。数据库迁移在启动 API 前执行。
# 同一镜像也用于服务端采集运行器：内置 Playwright 与 Chromium，无需本机浏览器。
FROM python:3.13.17-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    GM_STATIC_DIR=/app/web PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    GM_PROFILE_ROOT=/var/lib/g-manager/profiles PYTHONPATH=/app
WORKDIR /app
COPY backend/requirements.txt ./requirements.txt
COPY collector/requirements-server.txt ./requirements-server.txt
RUN python -m pip install -r requirements.txt -r requirements-server.txt \
 && groupadd --gid 10001 gmanager && useradd --uid 10001 --gid 10001 --no-create-home gmanager \
 && install -d -o 10001 -g 10001 -m 0750 /var/lib/g-manager/evidence /var/lib/g-manager/profiles /var/lib/g-manager/runner
# Playwright 自带的 Node 驱动在 arm64 上依赖 libatomic1；先装它再装浏览器。
# Chromium 及其系统依赖由 Playwright 安装；中日韩字体保证页面与截图不缺字；xvfb/openbox/x11vnc/novnc 用于云端环境可视化浏览。
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 fonts-noto-cjk xvfb openbox x11vnc novnc \
 && rm -rf /var/lib/apt/lists/*
RUN python -m playwright install --with-deps chromium && chmod -R a+rX /ms-playwright
COPY backend/ ./
COPY collector/gm_collector /app/gm_collector
COPY --from=frontend /build/dist /app/web
USER 10001:10001
EXPOSE 8000
CMD ["/bin/sh", "-ec", "alembic upgrade head && exec uvicorn server.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips '*' --no-access-log"]
