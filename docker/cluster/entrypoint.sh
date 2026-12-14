#!/bin/sh
set -eu
umask 077
cd /opt/cluster
role=$(cat /bundle/role)
case "$role" in
    production-voter|production-dr) [ "${MF_CLUSTER_LAB:-}" != 1 ] || exit 1 ;;
    lab-voter|lab-dr) [ "${MF_CLUSTER_LAB:-}" = 1 ] || exit 1 ;;
    *) exit 1 ;;
esac
# Copy only this process's files to a private tmpfs. Never change bind-mounted keys.
install -d -m 700 -o postgres -g postgres /etc/cluster /etc/cluster/pki /run/cluster
copy() {
    for item in "$@"; do
        install -m 600 -o postgres -g postgres "/bundle/$item" "/etc/cluster/$item"
    done
}
case "$1" in
    etcd)
        copy etcd.yml pki/peer-ca.crt pki/peer.crt pki/peer.key pki/etcd-ca.crt pki/etcd-server.crt pki/etcd-server.key
        install -d -m 700 -o postgres -g postgres /var/lib/etcd
        if [ ! -d /var/lib/etcd/data/member ] && [ "${MF_INITIALIZE_DCS:-}" != yes ]; then
            echo "Empty consensus volume. Bootstrap requires explicit initialization." >&2
            exit 1
        fi
        exec gosu postgres etcd --config-file=/etc/cluster/etcd.yml ;;
    proxy)
        copy haproxy.cfg pki/rest.pem pki/rest-ca.crt
        exec gosu postgres haproxy -W -db -f /etc/cluster/haproxy.cfg ;;
    db|recovery)
        copy archive.json
        lab=
        if [ "${MF_CLUSTER_LAB:-}" = 1 ]; then
            lab=--lab
            if [ "$1" = db ]; then chown postgres:postgres /repository; fi
        fi
        gosu postgres python /opt/cluster/archive.py configure $lab
        if [ "$1" = recovery ]; then
            if [ ! -d /recovery/.restore ] && [ ! -d /recovery/pgdata ]; then
                [ -z "$(ls -A /recovery)" ] || exit 1
                install -d -m 700 -o postgres -g postgres /recovery
            fi
            exec gosu postgres sleep infinity
        fi
        copy patroni.yml pki/rest-ca.crt pki/rest.crt pki/rest.key pki/etcd-ca.crt \
             pki/etcd-client.crt pki/etcd-client.key pki/postgres-ca.crt pki/postgres.crt pki/postgres.key
        install -d -m 700 -o postgres -g postgres /var/run/postgresql /var/lib/postgresql/data
        if [ "${role%-*}" = production ]; then
            gosu postgres test -w /dev/watchdog || { echo 'Required watchdog unavailable' >&2; exit 1; }
        fi
        exec gosu postgres patroni /etc/cluster/patroni.yml ;;
    *) exit 1 ;;
esac
