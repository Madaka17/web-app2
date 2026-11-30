# openplot-web on the Raspberry Pi: build the Vite site, serve it with nginx.
# Build context = repo root. nginx proxies /api/ to openplot-api on 127.0.0.1:3030.
FROM node:22-slim AS build
WORKDIR /src
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run build

FROM nginx:alpine
COPY --from=build /src/dist /usr/share/nginx/html
COPY deploy/pi/nginx.conf /etc/nginx/conf.d/default.conf
