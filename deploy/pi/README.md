# Pi deployment

The Raspberry Pi builds two containers from this repo (build context = repo root):

- `openplot-api`: `deploy/pi/api.Dockerfile`, Flask model API on 127.0.0.1:3030.
  The model takes about a minute to load after a restart.
- `openplot-web`: `deploy/pi/web.Dockerfile`, which builds the Vite site and serves it
  with nginx on 127.0.0.1:4173 (`deploy/pi/nginx.conf`, which proxies `/api/`).

Each Dockerfile has its own `<name>.dockerignore`, so `.env` never goes into an image.
On the Pi, `.env` stays git-ignored at the repo root and is mounted into the API.
The compose services live in `/mnt/ssd/home-stack/docker-compose.yml`.
Update from a dev machine with the `deploy` script, which reads `.deploy` at the repo root.
