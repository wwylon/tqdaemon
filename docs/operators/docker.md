# Run tqdaemon in Docker

Files are in `packaging/docker/`: `Dockerfile`, `entrypoint.sh`, `compose.yaml`, `unraid-template.xml`.
The image installs tqdaemon from PyPI.

Tasks run **inside** the container: only commands installed there, or mounted in, can run. For a project with its
own toolchain, build your own image on top of this one, or run a [`tq worker`](../WORKER_SETUP.md) on the host.

## Start

Set a long random token (the web UI listens on all interfaces inside the container), then:

```bash
cd packaging/docker
export TQ_AUTH_TOKEN="$(openssl rand -hex 32)"
docker compose up -d
```

Open <http://127.0.0.1:8765> and sign in with the token. The compose file publishes port 8765 on every interface
of the host; change the mapping to `127.0.0.1:8765:8765` to keep it local.

## Add a project

Mount the project folder (see the commented line in `compose.yaml`), then register it:

```bash
docker compose exec tqdaemon tq init myproject --root /projects/myproject
```

## Limits

- GPUs need the NVIDIA container toolkit and the commented `deploy:` block in `compose.yaml`.
- Memory figures come from what the container can see, which may not match a container memory limit.
- `unraid-template.xml` is a template: build and push the image first, then replace `OWNER` with your registry name.
- The setup has not been tested end to end; please report problems.
