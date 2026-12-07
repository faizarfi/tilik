FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=7860 \
    APP_ENV=production \
    FLASK_DEBUG=false \
    SESSION_COOKIE_SECURE=true

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        libfreetype6 \
        libjpeg62-turbo \
        libpng16-16 \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -u 1000 user
WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r /app/requirements.txt gunicorn

COPY --chown=user:user . /app
RUN mkdir -p /app/storage_private/field-reports/photos \
             /app/storage_private/field-reports/signatures \
             /app/storage_private/proofs/batches \
             /app/storage_private/proofs/incidents \
    && chown -R user:user /app/storage_private

USER user
EXPOSE 7860

CMD ["sh", "-c", "gunicorn app:app --bind 0.0.0.0:${PORT:-7860} --workers 2 --timeout 120"]
