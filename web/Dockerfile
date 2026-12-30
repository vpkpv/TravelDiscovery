FROM node:20-alpine AS build
WORKDIR /app
COPY package*.json ./
RUN npm ci
COPY . .
RUN npm run build
# One value per built image, stable across however many container instances
# Cloud Run spins up from it (cold starts, autoscaling) — unlike config.js's
# per-container-start regeneration below, this must NOT change on every
# container boot, only on an actual new deploy. Lets the running app detect
# "a newer build exists" (see src/UpdateBanner.jsx) — added specifically for
# iOS's "Add to Home Screen" standalone mode, which can keep serving an old
# cached build long after a deploy, well past what Cache-Control headers
# alone fixed for a regular Safari tab (confirmed live).
RUN echo "{\"version\":\"$(date +%s%N)\"}" > dist/version.json

FROM nginx:alpine
COPY --from=build /app/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY config.js.template /etc/nginx/templates/config.js.template
COPY docker-entrypoint.d/40-inject-config.sh /docker-entrypoint.d/40-inject-config.sh
RUN chmod +x /docker-entrypoint.d/40-inject-config.sh

EXPOSE 8080
