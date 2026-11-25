# Sealed replay box

The box runs the transcription study in a private OpenCode, Git and Workflowy environment. The 11:42 continuation and the chained Conductor close use the original kit. The job-start replay uses `kit/option3`; the frozen cuts are independent.

## Prove the job-start replay

Use `bash replay_box/box.sh` for each command, from the checkout that will run the study. The kit is under `oc-scratch/opencode-companion/ab-replay/`, outside Git. `kit build --only option3,option3-go` builds the start snapshot and stages the static Go route. Rebuilding measurements needs the original checked OpenAI and Gemini archive exports; do not re-export them for an ordinary run. See [ap:PWMH6K] for the input witnesses.

```sh
bash replay_box/box.sh prove negative --option3 --run probe3
bash replay_box/box.sh prove script3 --run script3
bash replay_box/box.sh prove capture --option3 --arm A --run cap3-A
bash replay_box/box.sh prove capture --option3 --arm B --run cap3-B
bash replay_box/box.sh prove capture --option3 --arm C --run cap3-C
bash replay_box/box.sh prove capture --option3 --arm A --run cap3-fast --opening-reference
bash replay_box/box.sh prove diff3 cap3-A cap3-B cap3-C cap3-fast
```

The capture uses the original session ID in a private empty database and plays back one tool-call event stream. No model call goes upstream. The literal launch request is the same in all arms; the following request is the first one carrying the job note. Compare both. The historical usage tap retained facts, not raw bodies. The Standard body must match the offline Fast reconstruction after the tier edits, and the reconstruction must match the original tap facts.

For a historical byte comparison just past midnight Eastern time, use a capture-only `REPLAY_CAPTURE_TZ` that still gives the original local date. For example, `Pacific/Pago_Pago` gives November 24 for UTC times before 11:00 on November 25. This never changes a real run's clock.

The side-channel probe sends no model calls. It compares the native addition and first steer with the archived messages and drives the cut's actual `oc_ask.py` formatter and Q&A against the local stub. The study itself used a `steer --asks` command, not `ask`.
