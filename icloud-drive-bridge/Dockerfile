FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    ICLOUD_SESSION_DIR=/data/session \
    DATA_DIR=/data \
    HOME=/data/session

WORKDIR /srv
COPY requirements.lock pip-openssl.cnf ./
RUN OPENSSL_CONF=/srv/pip-openssl.cnf pip install --require-hashes -r requirements.lock && pip check \
    && groupadd --gid 1000 bridge \
    && useradd --uid 1000 --gid bridge --no-create-home --home-dir /data/session bridge
COPY app ./app
COPY run.sh ./run.sh
RUN chmod -R a-w /srv
EXPOSE 8080 8099
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/')" || exit 1
CMD ["sh", "/srv/run.sh"]
