#!/bin/sh
# Keep the pre-rename install root resolvable inside the image.
#
# The image now installs under /opt/iskra.  Docker objects that still name the
# old container path (an existing volume declaration, a compose override, an
# operator's `docker exec /opt/hermes/...` muscle memory) keep resolving through
# this alias.  A bind mount mounted AT /opt/hermes shadows the alias; in that
# case the old path is owned by the mount and must not be replaced.
set -eu

if [ -L /opt/hermes ]; then
    exit 0
fi
if [ -e /opt/hermes ]; then
    # A real directory (usually a bind mount) owns the legacy path.
    exit 0
fi
ln -s /opt/iskra /opt/hermes
