@echo off
rem ?? EPC ????? Chrome(?? profile via junction + CDP 9222)
start "" "C:\Program Files\Google\Chrome\Application\chrome.exe" --user-data-dir="C:\Users\Administrator\Documents\LineChat\ExpediaSync\.chrome-real" --remote-debugging-port=9222 --no-first-run --no-default-browser-check

