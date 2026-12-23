ARG           DENO_VERSION=2.8.0
FROM          denoland/deno:bin-${DENO_VERSION} AS deno
FROM          python:3.11-slim-bookworm

LABEL         org.opencontainers.image.title="red-yt-dlp" \
              org.opencontainers.image.description="Red-DiscordBot runtime with yt-dlp, FFmpeg, and Deno" \
              org.opencontainers.image.licenses="MIT"

COPY          --from=deno /deno /usr/local/bin/deno
ENV           DENO_NO_UPDATE_CHECK=1 \
              DENO_NO_PROMPT=1 \
              PIP_DISABLE_PIP_VERSION_CHECK=1

# OS security updates are intentionally picked up by each scheduled rebuild.
# hadolint ignore=DL3008
RUN           mkdir -p /usr/share/man/man1 \
              && apt-get update \
              && apt-get install -y --no-install-recommends \
                     git \
                     ca-certificates \
                     dnsutils \
                     iproute2 \
                     wget \
                     curl \
                     xz-utils \
                     openjdk-17-jre-headless \
                     zlib1g-dev \
                     libffi-dev \
                     libmagickwand-dev \
                     unzip \
                     libaa1-dev \
                     build-essential \
                     tk-dev \
                     libncurses5-dev \
                     libncursesw5-dev \
                     libreadline-dev \
                     libdb5.3-dev \
                     libgdbm-dev \
                     libsqlite3-dev \
                     libssl-dev \
                     libbz2-dev \
                     libexpat1-dev \
                     liblzma-dev \
                     ffmpeg \
                     imagemagick \
                     tini \
              && rm -rf /var/lib/apt/lists/*

# Red's update notice looks in Python's system scripts directory even when
# Pelican installs Red under /home/container/.local.
RUN           python -m pip install --no-cache-dir "redbot-update==1.2.0" \
              && test -x "$(python -c 'import redbot_update; print(redbot_update.find_redbot_update_bin())')"

# yt-dlp is intentionally upgraded by each scheduled rebuild because extractors
# must track frequent upstream site changes.
# hadolint ignore=DL3013
RUN           python -m pip install --no-cache-dir --upgrade pip \
              && python -m pip install --no-cache-dir \
                     "yt-dlp[default,curl-cffi]" \
              && python -c "import yt_dlp" \
              && ffmpeg -version >/dev/null \
              && deno --version >/dev/null

## Setup user and working directory
RUN           useradd -m -d /home/container -s /bin/bash container \
              && mkdir -p /home/container/.config/Red-DiscordBot \
              && chown -R container:container /home/container \
              && ln -s /home/container/.config/Red-DiscordBot /usr/local/share/Red-DiscordBot
USER          container
ENV           USER=container HOME=/home/container
WORKDIR       /home/container

STOPSIGNAL SIGINT

COPY          --chown=container:container --chmod=755 ./entrypoint.sh /entrypoint.sh
ENTRYPOINT    ["/usr/bin/tini", "-g", "--"]
CMD           ["/entrypoint.sh"]
