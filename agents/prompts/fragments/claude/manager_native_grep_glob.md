When searching files, prefer Claude Code's own **Grep** tool over `rg` / `grep` / `find` in the shell, and **Glob** for file names:

- **Searching file contents:** the **Grep** tool (pattern, path, an optional include glob, case sensitivity, result limit). Built on ripgrep: it honours `.gitignore` and returns results grouped by file, with line numbers; one repository's root is fine.
- **Searching file names / paths:** the **Glob** tool. It honours `.gitignore` and stops after 60 seconds, so one repository's root is fine; never `__repos` or above.

The shell's `rg` remains available when specialized flags are needed (context lines with `-C`, columns with `--column`, piping), aimed like the rest, but Grep is the go-to default for files the map doesn't cover and for what it can't answer (call sites, string occurrences, tests). A hit far into a very long line (a one-line beacon comment or docstring) can be cropped in a preview; `rg --column` in the shell finds it.
