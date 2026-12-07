#!/usr/bin/env bash
set -euo pipefail

rsync -avz --delete \
  --exclude=".venv" \
  --exclude="__pycache__" \
  --exclude=".pytest_cache" \
  --exclude="*.session" \
  --exclude="spb_house_chats_session.session" \
  . root@138.124.60.234:/root/searchchats_bot
