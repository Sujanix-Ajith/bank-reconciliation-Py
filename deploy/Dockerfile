FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 TZ=Asia/Kolkata
RUN apt-get update && apt-get install -y --no-install-recommends tzdata && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home bankrecon && mkdir -p /data/bankrecon && chown bankrecon /data/bankrecon
WORKDIR /srv/bankrecon
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
USER bankrecon
EXPOSE 8000
CMD ["sh", "deploy/start.sh"]
