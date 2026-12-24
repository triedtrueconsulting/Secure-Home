# Opens the dashboard on the main screen, and again if it ever closes.
if [ "$(tty)" = /dev/tty1 ] && [ -e /etc/secure-home/ready ]; then
  startx /usr/bin/bash ~/.dashboard -- -nolisten tcp vt1 >"$XDG_RUNTIME_DIR/dashboard.log" 2>&1
  sleep 3
  exit
fi
