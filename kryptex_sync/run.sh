#!/bin/sh
set -eu
umask 077
mkdir -p /data/browser /data/downloads
chown -R app:app /data
Xvfb :0 -screen 0 1280x800x24 -nolisten tcp >/dev/null &
for attempt in $(seq 1 30); do
    test -S /tmp/.X11-unix/X0 && break
    sleep 1
done
test -S /tmp/.X11-unix/X0
runuser -u app -- openbox >/dev/null 2>&1 &
runuser -u app -- sh -c 'while true; do x11vnc -display :0 -localhost -nopw -forever -shared -rfbport 5900 -noshm -quiet; sleep 5; done' &
runuser -u app -- websockify --web=/usr/share/novnc 127.0.0.1:6080 127.0.0.1:5900 &
nginx -c /opt/kryptex/nginx.conf
exec python3 -c 'import os, pwd; user = pwd.getpwnam("app"); os.initgroups(user.pw_name, user.pw_gid); os.setgid(user.pw_gid); os.setuid(user.pw_uid); os.execvp("python3", ["python3", "/opt/kryptex/server.py"])'
