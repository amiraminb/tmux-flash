#!/bin/sh
# Load with: run-shell /path/to/tmux-flash/flash.tmux
set -eu

directory=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
key=$(tmux show-option -gqv @flash-key)
backward_key=$(tmux show-option -gqv @flash-backward-key)

# Prepare a floating pane off-screen; the helper reveals it after its first frame.
script=$(printf '%s' "$directory/overlay.sh" | sed 's/\\/\\\\/g; s/"/\\"/g; s/#/##/g')

# Keep the source's active colours and automatic window name during the handoff.
# The literal placeholder distinguishes inherited options from local overrides.
prepare=
restore=
for option in window-style pane-border-style automatic-rename-format; do
    scope=p
    case "$option" in
        window-style) value="##{E:@flash-$option},##{E:window-active-style}" ;;
        pane-border-style) value="##{E:pane-active-border-style}" ;;
        automatic-rename-format) scope=w; value="##{E:@flash-$option}" ;;
    esac
    prepare="$prepare \
        set-option -pF -t #{pane_id} @flash-$option '##{$option}' ; \
        set-option -${scope}oq -t #{pane_id} $option '##{@flash-$option}' ; \
        set-option -pF -t #{pane_id} @flash-restore-$option '##{$option}' ; \
        set-option -${scope}F -t #{pane_id} $option '$value' ;"
    restore="$restore \
        if-shell -F -t #{pane_id} '##{==:##{@flash-restore-$option},##{l:##{@flash-$option}}}' { \
            set-option -${scope}qu -t #{pane_id} $option \
        } { \
            set-option -${scope}F -t #{pane_id} $option '##{@flash-restore-$option}' \
        } ; \
        set-option -pqu -t #{pane_id} @flash-$option ; \
        set-option -pqu -t #{pane_id} @flash-restore-$option ;"
done

bind_flash() {
    # -C expands dimensions when f/F is pressed without spawning a shell.
    # -W waits for the helper to exit before replaying a normal copy-mode key.
    # ## defers replay-key expansion until after the overlay has exited.
    # A separate command group lets restoration run even if new-pane fails.
    tmux bind-key -T copy-mode-vi "$1" run-shell -C \
        "set-option -pqu -t #{pane_id} @flash-replay-key ; \
        $prepare \
        if-shell -F 1 { \
            new-pane -O -K -W -B none -s '#{window-style},#{window-active-style}' -T '##{pane_title}' -x #{pane_width} -y #{pane_height} -X -#{pane_width} -Y -#{pane_height} sh \"$script\" #{pane_id} \"#{client_name}\" $2 \
        } ; \
        $restore \
        if-shell -F -t #{pane_id} '##{!=:##{@flash-replay-key},}' { \
            run-shell -t #{pane_id} -C \"send-keys -K -c '#{client_name}' -t #{pane_id} ##{q:@flash-replay-key}\" ; \
            set-option -pqu -t #{pane_id} @flash-replay-key \
        }"
}

bind_flash "${key:-f}" forward
bind_flash "${backward_key:-F}" backward
