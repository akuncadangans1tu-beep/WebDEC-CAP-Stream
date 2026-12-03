#!/bin/sh
mkdir -p /app/logs
icecast2 -c /app/icecast-render.xml &
sleep 2
exec python bot.py
