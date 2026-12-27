FROM docker:27-cli AS dockercli
FROM python:3.12-slim-bookworm

COPY --from=dockercli /usr/local/bin/docker /usr/local/bin/docker
ENV PATH="/usr/local/bin:${PATH}"

# Системні залежності:
# - ffmpeg/ffprobe: конвертер (yt-dlp postprocess)
# - bash: PTY shell для HataOS terminal
# - curl/speedtest-cli: мережеві утиліти й /cmd speedtest у боті
# - tesseract-ocr(+ukr): локальне розпізнавання скрінів заправок (🚗 Авто)
ARG DOCKER_COMPOSE_VERSION=2.32.4
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        iputils-ping \
        curl \
        ca-certificates \
        speedtest-cli \
        ffmpeg \
        bash \
        wget \
        tesseract-ocr \
        tesseract-ocr-ukr \
    && rm -rf /var/lib/apt/lists/* \
    && if ! getent group 101 >/dev/null 2>&1; then \
         groupadd -g 101 telegram-bot-api; \
       fi \
    && if ! getent passwd 101 >/dev/null 2>&1; then \
         useradd -u 101 -g 101 --system --no-create-home --shell /usr/sbin/nologin telegram-bot-api; \
       fi \
    && arch="$(uname -m)" \
    && case "$arch" in x86_64) darch=x86_64 ;; aarch64|arm64) darch=aarch64 ;; *) darch="$arch" ;; esac \
    && mkdir -p /usr/local/lib/docker/cli-plugins \
    && curl -fsSL "https://github.com/docker/compose/releases/download/v${DOCKER_COMPOSE_VERSION}/docker-compose-linux-${darch}" \
        -o /usr/local/lib/docker/cli-plugins/docker-compose \
    && chmod +x /usr/local/lib/docker/cli-plugins/docker-compose

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

COPY . .

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

ENTRYPOINT ["/entrypoint.sh"]
CMD ["python", "main.py"]
