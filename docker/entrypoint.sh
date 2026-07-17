#!/usr/bin/env bash
set -Eeuo pipefail

cd /home/container

# Set environment variable that holds the Internal Docker IP
INTERNAL_IP=$(ip route get 1 | awk '{print $(NF-2);exit}')
export INTERNAL_IP

# Replace Startup Variables
MODIFIED_STARTUP=$(sed -e 's/{{/${/g' -e 's/}}/}/g' <<< "${STARTUP:?STARTUP must be set}")
printf ':/home/container$ %s\n' "${MODIFIED_STARTUP}"

# Run the Server
exec /bin/bash -c "${MODIFIED_STARTUP}"
