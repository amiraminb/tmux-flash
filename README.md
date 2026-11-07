# tmux-flash

Flash-style character jumps in tmux copy mode. One small Python helper, no pip packages or background process.

## Use

1. Enter copy mode (`prefix` + `[` by default).
2. Press **`f`** to enter Flash mode and dim text **after** the cursor, or **`F`** to dim text **before** it.
3. Type a character to jump to its **next** (`f`) or **previous** (`F`) occurrence.
4. Optionally press a **highlighted label** to jump farther in that direction.

Matches are case-sensitive and cover the visible pane, including scrolled-back text. The first jump happens immediately after the search character. Up to **22 further matches** in that direction receive unique labels, one per available letter. Every label makes a single jump.

`Esc` or `Ctrl-c` dismisses the hints and keeps the first jump. Any other key that isn't a displayed label dismisses the hints and runs its normal tmux action—so `y` works immediately after `f` + a character.

Labels are lowercase: `asfghjklqwertuiozxvbnm`, matching the Neovim setup and excluding `y`, `c`, `d`, and `p`.

The cursor stays in copy mode. Start a selection with `v`, then use `f` to extend it to a target.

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

1. `f`/`F` opens a borderless, pane-sized popup styled like the active pane. A tiny bootstrap paints the pane text before Python starts.
2. The helper captures copy mode's visible text, original colors, and cursor position with `capture-pane -e -M`, dims only the chosen direction, and waits for a character.
3. It moves the copy cursor to the next or previous match using native tmux commands, then assigns your 22 labels to the following matches in that direction.
4. The popup displays those labels, with the cursor at the first match.
5. Choosing a label moves the cursor again and closes the popup. A normal key is forwarded after the popup closes. The viewport and selection anchor are preserved.

Python starts once per search, with site-package loading disabled (`python3 -S`). Matching and label selection happen in memory; there is no background process or package dependency.

Rendering uses buffered ANSI frames and synchronized updates. It keeps text on screen during redraws and popup teardown, avoiding alternate-screen switches and screen clears.

The binding uses the `copy-mode-vi` key table (`set -g mode-keys vi`).

## Test

```sh
python3 -m unittest discover -s tests -v
```

Tests use a separate tmux server and leave your sessions alone.
