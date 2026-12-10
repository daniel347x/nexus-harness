# Sealed replay box

The box runs the transcription study in a private OpenCode, Git and Workflowy environment. The 11:42 continuation and the chained Conductor close use the original kit. The job-start replay uses `kit/option3`; the frozen cuts are independent.

## Prove the job-start replay

Use `bash replay_box/box.sh` from the frozen checkout. The kit is under `oc-scratch/opencode-companion/ab-replay/`, outside Git. Keep the late-cut kit and earlier runs intact. `kit build --only option3` builds the start snapshot from the preserved kit; `kit build --only option3-go` stages a static Go key if one is not already there. Neither is part of a normal run. Rebuilding measurements needs the original checked OpenAI and Gemini archive exports. See [ap:PWMH6K] for the fixture inventory and proof receipts.

Never combine `--simplify-by-decoration` and `--since-as-filter` in `git log` or `git rev-list`. Use the preserved refs, a dated reflog lookup, or a date-filtered log without decoration simplification. Do no heavy work in the live checkout.

Cap every heavy command, including Git beyond trivial reads, kit builds, and all box runs, and give every long command an explicit timeout. In a shell, define:

```sh
limited() ( ulimit -v 67108864 || exit; exec timeout --kill-after=20s "$@"; )
```

Each box command goes in its own background shell so its completion is reported without polling. Check `bash replay_box/box.sh login --status` before a run. Use the box's existing grant and one refresher, never a new login.

After the initial setup, the offline checks are:

```sh
limited 420s bash replay_box/box.sh prove negative --option3 --run probe3
limited 420s bash replay_box/box.sh prove script3 --run script3
limited 300s bash replay_box/box.sh prove capture --option3 --arm A --run cap3-A
limited 300s bash replay_box/box.sh prove capture --option3 --arm B --run cap3-B
limited 300s bash replay_box/box.sh prove capture --option3 --arm C --run cap3-C
limited 300s bash replay_box/box.sh prove capture --option3 --arm A --run cap3-fast --opening-reference
limited 30s bash replay_box/box.sh prove diff3 cap3-A cap3-B cap3-C cap3-fast
```

Use fresh names for every proof. The capture uses the original session ID in a private empty database and plays back one tool call. No model call goes upstream. The literal launch request is the same in all arms; the following request is the first one carrying the job note. The historical usage tap retained facts, not raw bodies. The Standard body must match the offline Fast reconstruction after the tier edits, and the reconstruction must match the original tap facts.

For a historical byte comparison just past midnight Eastern time, use a capture-only `REPLAY_CAPTURE_TZ` that still gives the original local date. For example, `Pacific/Pago_Pago` gives November 24 for UTC times before 11:00 on November 25. This never changes a real run's clock.

The side-channel probe compares the native addition and first steer with the archived messages and drives the cut's `oc_ask.py` formatter, measurement exports and helper launch against local services. No model call goes upstream. The study itself used a `steer --asks` command, not `ask`.

## Run the job-start replay

Once the Conductor opens scoring, run `limited 6300s bash replay_box/box.sh option3 --arm A --run A3-1`, then B, C and the next round, using the corresponding arm in the run name. Keep at most five boxes running. `--dry` labels a pilot never counted. The box uses a 90-minute worker deadline; if a run reaches it, keep its evidence and ask the Conductor before retrying. Use a new name for any approved rerun.

`runs/<run>/out/` has the run label and summary, transcript, scripted Conductor journal, helper exports, S5 lists, request bodies and the Option 1 `grader/` packet shape. Never run Git on a run folder from outside the box. Follow [ap:PWMH6K] for the Piece 6 runbook, including the inputs to keep fixed and the blind packet handoff.

## The model A/B at the 11:42 cut

`models.py` replays the same cut on other models ([ap:LE090B]). The worker's history up to the cut is rebuilt once without thinking: no reasoning part and no provider-native field. Every arm imports that one file, sets the session's model to its own and delivers #54 verbatim. Run it in a scratch root of its own: `REPLAY_ROOT=…/oc-scratch/opencode-companion/model-ab-1142`, with a copy of the late-cut kit and the box grant. `box.sh models kit` writes the rebuilt history and stages the Anthropic and Go keys. The box's OpenCode holds placeholders, and its proxy sends the real key to each host.

`box.sh models capture --arm A --run N` records an arm's first request with every route closed. `box.sh models diff` compares two captures: raw bytes within one wire format, and history, system text and tools across formats. `box.sh models run --arm A --run N` runs one arm, `--dry` for a run never counted. Its `out/usage.json` gives calls, tokens and the API value. Keep one refresher running for the GPT arms.

Round 2 ([ap:HF67P7]) adds one arm per model, each at the highest level its route offers; `arm@route` is a fallback route. Stage only the keys the arms need, e.g. `models kit --keys opencode-go ollama-cloud commandcode zai-coding-plan`. When the rebuilt history already exists, `kit` proves it is byte for byte a fresh rebuild and leaves it untouched. Each run keeps its model's catalog entry (`out/model-entry.json`): a model or level the box's catalog lacks stops the run before anything is sent, and a model without a `PRICES` row is priced from that entry. The run label's `final_answer` names the Result (`grader/result.md`) and the last assistant message by id, with its text in `grader/final-message.md`. `box.sh models sandbox --run N` checks, inside a box with every route closed, where a run can write; `out/sandbox-check.json` holds the probes, both mount tables and the verdict.

Round 3 ([ap:MU0691]) adds 15 arms through OpenRouter (`models kit --keys openrouter`). The proxy now also keeps each response as it relayed it, beside its request: `requests/NNNN.response` holds the bytes of the attempt that reached OpenCode, and `NNNN.response.json` holds each attempt's status and headers. From those, `out/usage.json` adds `usd_billed`, OpenRouter's own cost for each call, and the upstream provider that served it. The run label's `reasoning` counts the reasoning parts after #54. The readable ones are copied in order to `out/reasoning.md`; the parts stay in the session export as received.

Round 3's last arm, Meituan LongCat 2.5 on OpenCode Go (`longcat25-max`), ran on 2026-12-10 after Go's monthly reset. Its route offers no effort levels at all (reasoning on by default, a toggle only), so the arm carries `variant: None`: the session's model is sent without a level, exactly as choosing the model gives it, and `catalog_entry` accepts an arm that names none. The box binds the live OpenCode binary, which has moved on since rounds 1–3, so a later capture's tool list and one system line can differ from the control's; `models diff` shows it and the run's Result records it.
