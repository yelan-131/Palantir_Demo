FROM postgres:16-alpine AS dependencies
# Keep PostgreSQL binaries from the official image first in PATH.
RUN set -eu; \
    for n in 1 2 3; do \
      apk add --no-cache python3 py3-pip py3-psycopg2 py3-yaml py3-psutil py3-urllib3 \
        etcd etcd-ctl haproxy pgbackrest tini && break; test "$n" -lt 3; \
    done; \
    python3 -m venv --system-site-packages /opt/venv; \
    /opt/venv/bin/python -m pip install --no-cache-dir --retries 3 'patroni[etcd3]==4.1.5'; \
    /opt/venv/bin/patroni --version; etcd --version; etcdctl version; pgbackrest version; haproxy -v

ENV PATH="/opt/venv/bin:${PATH}" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /opt/cluster

FROM dependencies
COPY archive.py entrypoint.sh ./
ENTRYPOINT ["/sbin/tini", "--", "/bin/sh", "/opt/cluster/entrypoint.sh"]
CMD ["db"]
