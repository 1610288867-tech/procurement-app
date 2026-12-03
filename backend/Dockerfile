# 后端镜像（M19 / 阶段 1：交付底座）
#
# 三条取舍写在前面，避免后来者"顺手优化"掉：
#   1. 装 requirements.lock.txt 而不是 requirements.txt —— 镜像要可复现，
#      范围约束在开发机上用可以，进镜像会让两次构建装出不同版本。
#      代价是 lock 里含 pytest/ruff/mypy，镜像大几十 MB；本项目的取舍是
#      "镜像与 CI 用同一套锁定版本"，宁可大一点。
#   2. 不装 curl —— 健康检查用 Python 标准库发请求，少一个 apt 包、少一次
#      apt 索引更新（构建更快，攻击面更小）。
#   3. 以非 root 运行；uploads 目录在镜像里就建好并 chown，
#      这样命名卷第一次挂载时会继承属主，不会出现"容器里写不进附件"。

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# 依赖源（实测：容器内直连 pypi.org 装一个 fastapi 就要 4 分钟以上，
# 44 个包会挂到超时）。默认走清华镜像；海外/CI 构建时覆盖：
#   docker build --build-arg PIP_INDEX_URL=https://pypi.org/simple .
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ENV PIP_INDEX_URL=${PIP_INDEX_URL}

# 先拷依赖清单再拷代码：改代码不会让 pip 层失效
COPY requirements.txt requirements.lock.txt ./
RUN pip install --no-cache-dir -r requirements.lock.txt

COPY alembic.ini ./
COPY migrations ./migrations
COPY app ./app
# backend/scripts 进镜像：全容器部署在容器内跑种子（python -m scripts.seed），
# 不依赖宿主机 Python；.dockerignore 已同步放开 scripts/。
COPY scripts ./scripts

# 非 root + 可写的附件目录（UPLOAD_DIR 默认值在 config.py 里是 uploads，
# 容器里改到 /data/uploads，由 compose 用时覆盖）
RUN useradd --create-home --uid 10001 appuser \
    && mkdir -p /data/uploads \
    && chown -R appuser:appuser /app /data
USER appuser

EXPOSE 8000

# 用标准库探活：/health/live 只证明进程能响应，不查库（库里挂了要 /health/ready）
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
    CMD python -c "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=2).status == 200 else 1)"

CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
