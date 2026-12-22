# Steuer-Container: OliveTin-Dashboard + Generator + Idle-Watcher + docker compose
FROM jamesread/olivetin:3000.24.1@sha256:7f691595bb181c23e78075f877f6e74d9433561aa93498ef6a4cf3a2f3d15fa7

ARG GS_VERSION=dev
USER root

COPY requirements.txt /opt/gs/requirements.txt
RUN microdnf install -y --nodocs --setopt=install_weak_deps=0 python3 python3-pip procps-ng \
 && microdnf clean all \
 && python3 -m venv /opt/gs/venv \
 && /opt/gs/venv/bin/pip install --no-cache-dir --require-hashes -r /opt/gs/requirements.txt

COPY app/ /opt/gs/app/
COPY bin/ /opt/gs/bin/
COPY core/ /opt/gs/core/
COPY templates/ /opt/gs/templates/
COPY games.example.yml /opt/gs/games.example.yml

RUN chmod 755 /opt/gs/bin/* \
 && ln -sf /opt/gs/bin/gs /usr/local/bin/gs \
 && echo "${GS_VERSION}" > /opt/gs/VERSION

# Die Dashboard-Konfiguration liegt im Projektordner (generated/dashboard), nicht unter /config.
ENV GS_HOME=/opt/gs \
    STACK_ROOT=/mnt/user/appdata/gameserver-stack \
    GAMEDATA_ROOT=/mnt/user/appdata \
    TZ=Europe/Berlin

LABEL org.opencontainers.image.title="gameserver-stack" \
      org.opencontainers.image.description="Gameserver auf Unraid für Freunde: Dashboard mit Start/Stop, Idle-Stopp und WireGuard-Gateway" \
      org.opencontainers.image.licenses="MIT"

ENTRYPOINT ["/opt/gs/bin/entrypoint.sh"]
