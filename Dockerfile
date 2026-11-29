FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app/src

WORKDIR /app

COPY pyproject.toml README.md ./
RUN python -c "import subprocess, sys, tomllib; p = tomllib.load(open('pyproject.toml', 'rb')); subprocess.check_call([sys.executable, '-m', 'pip', 'install', *p['project']['dependencies']])"
COPY src ./src
COPY configs ./configs
COPY prompts ./prompts
RUN python -m pip install --no-deps .

RUN useradd --create-home --uid 10001 appuser
USER appuser

EXPOSE 8000
CMD ["kg-crag-api"]
