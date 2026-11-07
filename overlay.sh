#!/bin/sh
# The pane stays off-screen until Python has painted and positioned its cursor.
stty -echo
tmux set-option -p -t "$TMUX_PANE" remain-on-exit off
directory=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec python3 -S "$directory/flash.py" "$1" "$2" "$3"
