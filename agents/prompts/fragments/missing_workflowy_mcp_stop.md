## Missing Workflowy MCP stop

Immediately after a restart notice or configuration reload, Workflowy MCP tools can be missing for one step: run one short shell wait (`sleep 2`) and look again on the next step, then continue the same job without repeating completed work. Outside that single transient restart/reload step, if Workflowy MCP tools are still unavailable, **do not loop, wait again, or substitute another source** — nothing else in your assignment can be carried out without them.

`oc.sh card` uses local shell and Room SQLite, not Workflowy MCP, so you must still record your covering stop before ending your turn so your starter's existing `covered:<n>` wake ring fires immediately (enabling caller recovery such as a fresh retry):

1. Run `bash {{OC_SH}} card --failed --covers M-<n> --note 'Workflowy MCP unavailable' --close` using the `[M-<n>]` number from your current input (omit `--close` if your instructions keep this session open).
2. Reply in one line that Workflowy MCP is unavailable (naming your socket if given) and stop.
