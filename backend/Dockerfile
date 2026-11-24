FROM python:3.14-slim-bookworm
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home --uid 10001 clinic \
    && install -d -m 0750 -o clinic -g clinic /var/lib/clinic/files
COPY alembic.ini ./
COPY migrations ./migrations
COPY app ./app
USER clinic
