FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 BOT_DB_PATH=/data/city.sqlite3
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates && rm -rf /var/lib/apt/lists/*
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt
COPY *.py ./
COPY handlers/ handlers/
COPY certs/ certs/
RUN mkdir -p /data && python -c "from max_api import max_ssl_context; assert max_ssl_context() is not False"
VOLUME ["/data"]
CMD ["python", "bot.py"]
