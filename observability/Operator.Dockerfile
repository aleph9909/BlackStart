FROM node:24-bookworm-slim AS frontend
WORKDIR /source
COPY web/package*.json ./
RUN npm ci --no-audit --no-fund
COPY web/ .
RUN npm run build

FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY pyproject.toml README.md ./
COPY packages ./packages
COPY services ./services
COPY docs ./docs
COPY --from=frontend /source/dist /app/web/dist
RUN pip install --no-cache-dir '.[operator]' \
    && useradd --uid 10001 --create-home blackstart \
    && install -d -o blackstart -g blackstart /var/lib/blackstart/live /var/lib/blackstart/work
USER 10001:10001
