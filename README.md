# tmux-flash

Flash-style character jumps in tmux copy mode. One small Python helper, no pip packages or background process.

## Use

1. Enter copy mode (`prefix` + `[` by default).
2. Press **`f`** to enter Flash mode and dim text **after** the cursor, or **`F`** to dim text **before** it.
3. Type a character to jump to its **next** (`f`) or **previous** (`F`) occurrence.
4. Optionally press a **highlighted label** (one or two keys) to jump farther in that direction.

Matches are case-sensitive and cover the visible pane, including scrolled-back text. The first jump happens immediately after the search character. With **22 or fewer further matches**, each match gets a one-key label. With more, the last letters of the label set become prefixes: the nearest matches keep one key, and farther matches get two keys (up to 484 labels). The second key shows in cyan. It is hidden when it would cover another target or go past the pane edge; press the prefix to see the second keys of that group.

`Esc` or `Ctrl-c` dismisses the hints and keeps the first jump. Any other key that isn't a displayed label dismisses the hints and runs its normal tmux action—so `y` works immediately after `f` + a character.

Labels are lowercase: `asfghjklqwertuiozxvbnm`, matching the Neovim setup and excluding `y`, `c`, `d`, and `p`.

The cursor stays in copy mode. Start a selection with `v`, then use `f` to extend it to a target. While Flash waits, the overlay paints the selection (character, line or rectangle) in your `mode-style` colors and extends it to the first match.

## Install

Requires **tmux 3.8+** and **Python 3 with curses** (standard on macOS and most Linux installations).

Clone the project wherever you prefer. For example:

```sh
git clone https://github.com/amiraminb/tmux-flash.git ~/.local/share/tmux-flash
```

Add `run-shell` to your tmux config, pointing to `flash.tmux` inside **that same directory**. For the example above, add this to `~/.config/tmux/tmux.conf`:

```tmux
run-shell "$HOME/.local/share/tmux-flash/flash.tmux"
```

If you chose another location, use `run-shell "/your/clone/path/flash.tmux"` instead. Then reload your config:

```sh
tmux source-file ~/.config/tmux/tmux.conf
```

To use another key, set it before loading:

```tmux
set -g @flash-key s
set -g @flash-backward-key S
```

## How it works

1. `f`/`F` creates a borderless floating overlay **off-screen**, keeping the original text and active-pane colors visible during startup.
2. The helper captures copy mode's visible text, original colors, and cursor position with `capture-pane -e -M`, then paints the first directionally dimmed frame.
3. After tmux acknowledges the complete frame, the overlay moves into place with its cursor already positioned. It then waits for a character.
4. The helper moves the copy cursor to the next or previous match using native tmux commands and displays one-key or two-key labels at further matches.
5. Choosing a label moves the cursor again and closes the overlay. A normal key is forwarded after it closes. The viewport, zoom, and selection anchor are preserved.

Python starts once per search, with site-package loading disabled (`python3 -S`). Matching and label selection happen in memory; there is no background process or package dependency.

Rendering uses buffered ANSI frames and synchronized updates. Preparing the overlay before revealing it avoids the popup's blank startup frame and top-left cursor jump. Teardown keeps the last frame intact until tmux reveals the original copy cursor. Source styles and the automatic window-name format are restored, including option inheritance.

The overlay is window-modal: other clients viewing the same window see it too.

The binding uses the `copy-mode-vi` key table (`set -g mode-keys vi`).

## Test

```sh
python3 -m unittest discover -s tests -v
```

Tests use a separate tmux server and leave your sessions alone.
