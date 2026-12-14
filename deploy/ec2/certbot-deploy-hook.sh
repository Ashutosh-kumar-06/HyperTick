#!/bin/sh
# Install as an executable file in Certbot's renewal-hooks/deploy directory.
set -eu
systemctl reload nginx
