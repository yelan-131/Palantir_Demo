#!/bin/sh
set -eu
read -r writer system generation < /ha/state
case "$writer" in a|b) ;; *) echo "Writer fenced" >&2; exit 1 ;; esac
cat >/tmp/router.conf <<EOF
worker_processes 1;
pid /tmp/nginx.pid;
error_log stderr warn;
events { worker_connections 2048; }
stream {
    resolver 127.0.0.11 valid=2s ipv6=off;
    server {
        listen 5432;
        set \$writer pg-$writer:5432;
        proxy_connect_timeout 4s;
        proxy_timeout 1h;
        proxy_pass \$writer;
    }
}
EOF
exec nginx -c /tmp/router.conf -g 'daemon off;'
