#!/bin/sh
# Load with: run-shell /path/to/tmux-flash/flash.tmux
set -eu

directory=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
key=$(tmux show-option -gqv @flash-key)
backward_key=$(tmux show-option -gqv @flash-backward-key)

# The tiny popup bootstrap paints text before Python's interpreter starts.
script=$(printf '%s' "$directory/popup.sh" | sed 's/\\/\\\\/g; s/"/\\"/g; s/#/##/g')
bind_flash() {
    # -C expands dimensions when f/F is pressed without spawning a shell.
    # ## defers replay-key expansion until after the popup has exited.
    tmux bind-key -T copy-mode-vi "$1" run-shell -C \
        "set-option -pqu -t #{pane_id} @flash-replay-key ; \
        display-popup -B -E -s '#{window-style},#{window-active-style}' -x P -y P -w #{pane_width} -h #{pane_height} sh \"$script\" #{pane_id} \"#{client_name}\" $2 #{e|+:#{copy_cursor_y},1} #{e|+:#{copy_cursor_x},1} ; \
        if-shell -F -t #{pane_id} '##{!=:##{@flash-replay-key},}' { \
            run-shell -t #{pane_id} -C \"send-keys -K -c '#{client_name}' -t #{pane_id} ##{q:@flash-replay-key}\" ; \
            set-option -pqu -t #{pane_id} @flash-replay-key \
        }"
}

bind_flash "${key:-f}" forward
bind_flash "${backward_key:-F}" backward
