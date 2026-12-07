# Idea: show the player on every monitor's taskbar (not started)

Discussed on 2026-12-07. Not being built yet. This file records what was decided so it can be picked up later.

## What it would do

Show a copy of the player on the taskbar of each monitor, instead of only on the main monitor.

## How it would be built

Today one window (`widget.py`) does everything. It would be split into:

- **One shared part** that reads what Spotify is playing, runs the tray icon and talks to the Spotify API.
- **One display per monitor** that sits on that monitor's taskbar and shows the shared state. Each remembers its own position (distance from the right edge of its taskbar).

## Decisions already made

| Question | Answer |
|---|---|
| If one monitor has a fullscreen app, does the player still show on the other monitor? | Yes. Each display hides only for fullscreen on its own monitor. |
| Does the search popup open above whichever player was clicked? | Yes. |
| Should there be a setting to turn the player off on one monitor? | No. |

## Things to keep in mind

- Do this together with, or after, the event-driven rewrite in `PLAN_event_architecture.md`, since both change how state flows through `widget.py`.
- Positioning and fullscreen detection are currently hard-wired to the primary screen.
