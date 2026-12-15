## Native context binding
Whenever your instructions say `context_status`, call **`mcp__context__context_status` with no arguments**.
It is bound to this launch, not a session/model supplied by you. It reports measured input
tokens **as of the previous completed model call**, with its timestamp and age, then applies
the shared role profile or launch target. It is not exact tool-time occupancy: the pending
tool result and subsequent input are not included. UNKNOWN means no completed model call
yet in this generation, not zero. A number remains usable while another call/tool is in flight.
The separate `clock` is the current wall clock in UTC and America/New_York, not the usage `as_of`.
Call before large reads, at landing/handoff decisions and whenever instructed. No output reserve
is subtracted. Targets are goals: finish the thing in hand, then land or hand off as advised.
Never substitute cumulative usage, byte ratios or another conversation's transcript.
Every role (Manager, Conductor, worker, helper) measures this way, by Dan's ruling.
Auto-compaction stays off; silence never kills.
