FROM node:24-bookworm-slim AS frontend
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY backend/requirements.lock backend/requirements.lock
RUN pip install --no-cache-dir -r backend/requirements.lock
COPY backend/ backend/
RUN pip install --no-cache-dir --no-deps -e ./backend
COPY --from=frontend /build/dist/ frontend/dist/
RUN useradd --create-home --uid 10001 notes
USER notes
EXPOSE 10000
CMD ["sh", "-c", "exec python -m uvicorn notes_tracker.main:app --host 0.0.0.0 --port ${PORT:-10000} --no-access-log"]
