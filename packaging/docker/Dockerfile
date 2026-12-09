# tqdaemon daemon + web UI in a container (Unraid / TrueNAS / any Docker host).
# Tasks run INSIDE this container: only commands installed here (or mounted in) can run.
# For a project that needs its own toolchain, build FROM this image or run a `tq worker` on the host instead.
FROM python:3.12-slim

ARG TQDAEMON_VERSION
RUN pip install --no-cache-dir "tqdaemon${TQDAEMON_VERSION:+==$TQDAEMON_VERSION}"

# State (SQLite DB, logs, messages) lives here; mount a volume.
ENV TQDAEMON_HOME=/data
VOLUME /data
EXPOSE 8765

COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
ENTRYPOINT ["/entrypoint.sh"]
