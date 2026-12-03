FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000

# libpq-dev/build-essential are only needed if a wheel has to be compiled (psycopg2-binary normally ships wheels).
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/
RUN pip install --no-cache-dir -r requirements.txt

COPY . /app/

# Static files for WhiteNoise; a placeholder secret is enough for collectstatic at build time.
RUN DJANGO_SECRET_KEY=build-only python manage.py collectstatic --noinput

# Run as an unprivileged user.
RUN useradd --create-home --uid 10001 appuser && chown -R appuser /app
USER appuser

EXPOSE 8000

# Healthy once the API answers (the endpoint also checks the database connection).
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \
    CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:%s/api/health/' % os.environ.get('PORT','8000'), timeout=8)"

# Apply migrations and seed the project catalogue, then serve. (Same steps Render runs at build time.)
CMD ["sh", "-c", "python manage.py migrate --noinput && python manage.py seed_projects && exec gunicorn config.wsgi:application --bind 0.0.0.0:${PORT} --workers 2 --timeout 120"]
