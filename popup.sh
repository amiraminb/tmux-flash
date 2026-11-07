#!/bin/sh
# Prepaint the pane before Python starts, so startup keeps text on screen.
# Hide and position the cursor before stty or any tmux round trip.
printf '\033[?25l\033[%s;%sH' "$4" "$5"
stty -echo
if content=$(tmux capture-pane -p -e -M -t "$1" \
    -S '#{e|-:0,#{scroll_position}}' \
    -E '#{e|-:#{e|-:#{pane_height},1},#{scroll_position}}'); then
    printf '\033[?2026h\033[?25l\033[?7l\033[H%s\033[%s;%sH\033[?2026l' "$content" "$4" "$5"
fi
directory=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec python3 -S "$directory/flash.py" "$1" "$2" "$3"
