# syntax=docker/dockerfile:1.7
# Operations dashboard (spec 6a, FR-6a-6): static build served by unprivileged nginx.
# The API and Keycloak origins are public, build-time values (a browser app holds no secrets).
ARG API_URL=http://localhost:8000
ARG OIDC_AUTHORITY=http://localhost:8180/realms/promoops
ARG OIDC_ORIGIN=http://localhost:8180

FROM node:24-alpine@sha256:0b019592717d952c939500c73f855a8441f7b6d0b9ad4b4cdcaf086c7de477c4 AS build
ARG API_URL
ARG OIDC_AUTHORITY
WORKDIR /web
COPY package.json package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund
COPY index.html vite.config.ts tsconfig.json tsconfig.app.json tsconfig.node.json components.json ./
COPY public ./public
COPY src ./src
ENV VITE_API_URL=${API_URL} VITE_OIDC_AUTHORITY=${OIDC_AUTHORITY} VITE_OIDC_CLIENT_ID=promoops-web
RUN npm run build

FROM nginxinc/nginx-unprivileged:1.31.7-alpine3.24@sha256:b5047b9b76845eac124358373c6852377c52e4b05834a47647e955dd91cb8f1e AS runtime
ARG API_URL
ARG OIDC_ORIGIN
COPY --chown=root:root nginx.conf /etc/nginx/conf.d/default.conf
# Bake the exact origins into the Content-Security-Policy at build time (no envsubst at start, so the
# root filesystem can stay read-only).
USER root
# Security updates newer than the base image (spec 6c, image scan).
RUN apk upgrade --no-cache
RUN sed -i "s#__API_ORIGIN__#${API_URL}#g; s#__OIDC_ORIGIN__#${OIDC_ORIGIN}#g" /etc/nginx/conf.d/default.conf
USER 101
COPY --from=build --chown=root:root /web/dist /usr/share/nginx/html
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
  CMD wget -qO- http://127.0.0.1:8080/healthz >/dev/null || exit 1
