FROM node:22.16.0-alpine AS frontend
WORKDIR /src
COPY web/frontend/package*.json ./
RUN npm ci --legacy-peer-deps
COPY web/frontend/ ./
RUN npm run build
FROM python:3.12-slim
WORKDIR /srv/booking
COPY requirements.txt ./requirements.txt
COPY web/api/requirements.txt ./web-requirements.txt
RUN pip install --no-cache-dir -r requirements.txt -r web-requirements.txt 'jinja2>=3.1,<4' 'PyYAML>=6,<7' aiosqlite email-validator
RUN useradd --system --uid 10001 --no-create-home booking
COPY --chown=10001:10001 bot ./bot
COPY --chown=10001:10001 database ./database
COPY --chown=10001:10001 web/api ./web/api
COPY --chown=10001:10001 webapp ./webapp
COPY --chown=10001:10001 booking_intervals.py datetime_utils.py email_utils.py notification_rules.py servgo_auth.py ./
COPY --from=frontend --chown=10001:10001 /src/dist ./web/frontend/dist
USER 10001
CMD ["uvicorn","web.api.main:app","--host","127.0.0.1","--port","8000"]
