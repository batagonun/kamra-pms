#!/bin/bash
# Image build step: create the "localhost" site with payments + kamra.
# The passwords used here are thrown away by kamra-firstboot.
set -euxo pipefail
B=/home/frappe/frappe-bench
ROOT_PW="build-$(head -c 12 /dev/urandom | base64 | tr -dc 'A-Za-z0-9')"

mkdir -p /run/mysqld /var/lib/kamra /var/log/kamra
chown mysql:mysql /run/mysqld
chown frappe /var/lib/kamra /var/log/kamra

# Fresh data dir so it carries our settings (utf8mb4 etc.).
rm -rf /var/lib/mysql/*
mariadb-install-db --user=mysql --datadir=/var/lib/mysql --skip-test-db >/dev/null
/usr/sbin/mariadbd --user=mysql &
DBPID=$!
redis-server /etc/kamra/redis-cache.conf --daemonize yes
redis-server /etc/kamra/redis-queue.conf --daemonize yes
for i in $(seq 1 60); do mariadb-admin ping >/dev/null 2>&1 && break; sleep 1; done
# root over TCP from 127.0.0.1 (skip-name-resolve: 'localhost' is the socket only)
mariadb -uroot -e "ALTER USER 'root'@'localhost' IDENTIFIED VIA mysql_native_password USING PASSWORD('$ROOT_PW'); CREATE USER 'root'@'127.0.0.1' IDENTIFIED BY '$ROOT_PW'; GRANT ALL PRIVILEGES ON *.* TO 'root'@'127.0.0.1' WITH GRANT OPTION; FLUSH PRIVILEGES;"
umask 077; echo "$ROOT_PW" > /var/lib/kamra/build-root.pw; umask 022

cat > $B/sites/common_site_config.json <<JSON
{
 "db_host": "127.0.0.1",
 "db_port": 3306,
 "redis_cache": "redis://127.0.0.1:13000",
 "redis_queue": "redis://127.0.0.1:11000",
 "redis_socketio": "redis://127.0.0.1:11000",
 "socketio_port": 9000,
 "webserver_port": 8000,
 "default_site": "localhost",
 "serve_default_site": true,
 "use_redis_auth": false
}
JSON
chown frappe $B/sites/common_site_config.json

cd $B
KAMRA_RPW="$ROOT_PW" su frappe -s /bin/bash -c '
  set -e
  cd /home/frappe/frappe-bench
  bench new-site localhost \
    --db-root-username root --db-root-password "$KAMRA_RPW" \
    --admin-password "build-time-only-$RANDOM$RANDOM" \
    --mariadb-user-host-login-scope='%' \
    --install-app payments --install-app kamra
  bench use localhost
  bench --site localhost execute kamra.scripts.first_boot.execute
  bench --site localhost enable-scheduler
  bench --site localhost set-config host_name "http://localhost:8780"
  bench --site localhost set-config -p disable_update_nag 1
' </dev/null

# Arabic desk, Cairo time (the hotel can change both in System Settings).
su frappe -s /bin/bash -c 'cd /home/frappe/frappe-bench && bench --site localhost execute frappe.client.set_value --kwargs "{\"doctype\":\"System Settings\",\"name\":\"System Settings\",\"fieldname\":{\"language\":\"ar\",\"time_zone\":\"Africa/Cairo\",\"country\":\"Egypt\"}}"' </dev/null || true

# Nothing encrypted may exist yet: firstboot replaces the encryption key.
ENC=$(mariadb -uroot -p"$ROOT_PW" -N -e "SELECT COUNT(*) FROM \`$(python3 -c "import json;print(json.load(open('$B/sites/localhost/site_config.json'))['db_name'])")\`.__Auth WHERE encrypted=1")
echo "encrypted secrets at build: $ENC"
[ "$ENC" = "0" ] || { echo "encrypted secrets exist; firstboot would break them" >&2; exit 1; }

redis-cli -p 13000 shutdown nosave || true
redis-cli -p 11000 shutdown nosave || true
mariadb-admin -uroot -p"$ROOT_PW" shutdown
wait $DBPID || true
rm -f /var/lib/kamra/*.rdb
rm -rf $B/logs/* /var/log/kamra/* /tmp/* || true
