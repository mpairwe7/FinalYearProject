# syntax=docker/dockerfile:1.7
# =============================================================================
# URA Chatbot Frontend - Multi-stage Docker Build
# Uses Bun for dependency install and build, Node.js slim for runtime
# =============================================================================

# Base images are pinned by tag AND digest so a re-pushed tag cannot change
# what we build; Dependabot (docker ecosystem) moves both together.

# Stage 1: Install dependencies
FROM oven/bun:1.4.3-slim@sha256:14a223fa35747ec728bce300ef85888bc5f7958164d15bbba6a54b22b52a3288 AS deps
WORKDIR /app
COPY package.json bun.lock ./
RUN bun install --frozen-lockfile

# Stage 2: Build the Next.js application
FROM oven/bun:1.4.3-slim@sha256:14a223fa35747ec728bce300ef85888bc5f7958164d15bbba6a54b22b52a3288 AS builder
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY . .

ARG NEXT_PUBLIC_API_URL=http://localhost:8087
ARG INTERNAL_API_URL=http://127.0.0.1:8887
ARG NEXT_PUBLIC_OIDC_ISSUER="https://dev-s16d7m00eyrksjy2.us.auth0.com/"
ARG NEXT_PUBLIC_OIDC_CLIENT_ID="jjOlcY4Td9AmmaQZIPkxEY6dLO60YagX"
ARG NEXT_PUBLIC_OIDC_AUDIENCE="https://ura-chatbot/api"
ARG NEXT_PUBLIC_OIDC_SCOPE=""
# Must match a value registered at the provider (Auth0 "Allowed Logout URLs").
# Those are matched exactly: our HF Space is registered with /signin, the ngrok
# tunnel with the bare origin. Empty here means the origin.
ARG NEXT_PUBLIC_OIDC_POST_LOGOUT_PATH="/signin"
ARG NEXT_PUBLIC_DEV_SIGNIN=""
ENV NEXT_PUBLIC_API_URL=$NEXT_PUBLIC_API_URL
ENV INTERNAL_API_URL=$INTERNAL_API_URL
ENV NEXT_PUBLIC_OIDC_ISSUER=$NEXT_PUBLIC_OIDC_ISSUER
ENV NEXT_PUBLIC_OIDC_CLIENT_ID=$NEXT_PUBLIC_OIDC_CLIENT_ID
ENV NEXT_PUBLIC_OIDC_AUDIENCE=$NEXT_PUBLIC_OIDC_AUDIENCE
ENV NEXT_PUBLIC_OIDC_SCOPE=$NEXT_PUBLIC_OIDC_SCOPE
ENV NEXT_PUBLIC_OIDC_POST_LOGOUT_PATH=$NEXT_PUBLIC_OIDC_POST_LOGOUT_PATH
ENV NEXT_PUBLIC_DEV_SIGNIN=$NEXT_PUBLIC_DEV_SIGNIN
ENV NEXT_TELEMETRY_DISABLED=1

RUN bun run build

# Stage 3: Production runtime (minimal Node.js image)
# Node 24 LTS, the same major CI tests on (App/frontend/.nvmrc) and the Crane
# Cloud image ships. This ran node:26 while CI tested 24, and 26 is a Current
# (non-LTS) release until 2026-10-28; move .nvmrc, both Dockerfiles and
# engines together (App/tests/test_ci_supply_chain_policy.py enforces it).
FROM node:24-bookworm-slim@sha256:dc26ae92c9fb15cf6b1d63e20f0944b2efe0f115b20e00be48fb23fceb061c54 AS runner
WORKDIR /app

ENV NODE_ENV=production
ENV NEXT_TELEMETRY_DISABLED=1

# Security updates, strip unused build tools (npm/yarn/corepack) to eliminate CVEs in bundled CLI deps, and create non-root user.
# Naming fixed packages invalidates a cached layer when Debian publishes new errata:
# CVE-2026-85091 (zlib1g), CVE-2026-124851 (libzstd1),
# CVE-2026-53613 (util-linux family), and CVE-2026-136270 (glibc).
RUN apt-get update && apt-get upgrade -y && \
    apt-get install -y --no-install-recommends --only-upgrade \
        zlib1g libzstd1 \
        bsdutils libblkid1 libmount1 libsmartcols1 libuuid1 mount util-linux util-linux-extra \
        libc-bin libc6 && \
    rm -rf /var/lib/apt/lists/* && \
    rm -rf /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/corepack /opt/yarn* /usr/local/bin/npm /usr/local/bin/npx /usr/local/bin/yarn /usr/local/bin/yarnpkg /usr/local/bin/corepack && \
    groupadd --gid 10001 appuser && \
    useradd --uid 10001 --gid appuser --create-home --shell /usr/sbin/nologin appuser

# Copy standalone output from builder
COPY --from=builder --chown=appuser:appuser /app/.next/standalone ./
COPY --from=builder --chown=appuser:appuser /app/.next/static ./.next/static
COPY --from=builder --chown=appuser:appuser /app/public ./public

USER appuser
EXPOSE 3000
ENV PORT=3000
ENV HOSTNAME="0.0.0.0"

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD node -e "const http=require('http');const r=http.get('http://127.0.0.1:3000/',{timeout:3000},s=>{process.exit(s.statusCode===200?0:1)});r.on('error',()=>process.exit(1))"

CMD ["node", "server.js"]
