When a tool result says it was truncated or saved to a file, **read that file** (Read with an offset) instead of re-running the command that produced it.

**Paging in Read:** Claude Code's Read returns at most 2,000 lines per call; continue a longer file with an offset window.
