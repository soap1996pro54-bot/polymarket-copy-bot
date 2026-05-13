FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Install build tools needed for some transitive deps (eth-account
# pulls in cryptography wheels that occasionally need libffi headers
# on slim images).
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential libffi-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python deps first (better layer caching).
COPY pyproject.toml README.md ./
RUN pip install --upgrade pip && pip install .

# Now the source.
COPY src ./src
RUN pip install -e .

# config.yaml + .env are mounted via docker-compose at runtime, not baked in.
# data/ holds the SQLite file and should be a volume.
RUN mkdir -p /app/data

# Run as non-root.
RUN useradd --create-home --uid 1000 bot && chown -R bot:bot /app
USER bot

CMD ["copybot", "--config", "/app/config.yaml", "--env-file", "/app/.env", "--log-file", "/app/data/copybot.log"]
