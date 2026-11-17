#!/bin/bash
set -e
cd "$(dirname "$0")"
if [ -d "dist/Zotify Desktop.app" ]; then
    exec /usr/bin/open "dist/Zotify Desktop.app"
fi
if [ -x /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 ]; then
    exec /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 app.py
fi
exec python3 app.py
