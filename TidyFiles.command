#!/bin/sh
# Finder runs executable .command files in Terminal, sometimes with a minimal PATH.
set -eu
here=$(CDPATH= cd -P "$(dirname "$0")" && pwd)
exec /bin/sh "$here/start.sh"
