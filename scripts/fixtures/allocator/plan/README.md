# Plan solver fixtures

`real-look-2026-11-16.problem.json` is an unchanged copy of the recorded dry look
at `2026-11-16T22-27-09.276903Z`, from the allocator's local `looks` directory.
It has five programs, eighteen native windows, twenty-nine periods and unknown
backlogs. It is evidence of the producer's real shape, not a new default ladder.
Its older display-name model windows and older Kimi key are intentionally
preserved. The solver must not repair them by guessing aliases.

The plan merges future non-cash cuts less than fifteen minutes apart while
keeping the first acted endpoint and every cash-day cut. This fixture therefore
has twenty-six decision periods, but every actual reset remains a native limit;
spend and credit are split at the real reset, not at the merged plan boundary.
The recorded problem and its digest are unchanged.

The real-look R2 comparison records the global ChatGPT selector's LP relaxation
difference at a labelled relative tolerance of 1e-3, under the Conductor's later ruling.
Both answers must still pass the shared kernel and prove their continuous
stages; the solver's own relative 1e-6 stage protection is unchanged.

SHA-256: `11b9fa2e2dc31925b35f9eabe37e29b8a3e29e521e8eb77cde1a9385ede3a85d`.

The small mathematical fixtures and the seeded timing fleet are constructed in
`scripts/test_oc_allocator_plan.py`, using the compiler's language table.
