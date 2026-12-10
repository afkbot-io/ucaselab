#!/bin/sh
set -eu

origin=${PUBLIC_URL:-}
if [ -z "$origin" ]; then
    exit 0
fi
origin=${origin%/}
if ! printf '%s' "$origin" | LC_ALL=C grep -Exq 'https?://([A-Za-z0-9][A-Za-z0-9.-]*|\[[0-9A-Fa-f:]+\])(:[0-9]{1,5})?'; then
    echo "PUBLIC_URL must be an HTTP origin" >&2
    exit 1
fi

sed -i \
    -e "s|property=\"og:url\" content=\"/\"|property=\"og:url\" content=\"$origin/\"|" \
    -e "s|property=\"og:image\" content=\"/|property=\"og:image\" content=\"$origin/|" \
    /usr/share/nginx/html/index.html
