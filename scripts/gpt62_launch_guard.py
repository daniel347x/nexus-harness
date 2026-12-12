"""Dan's GPT-6.2 launch ruling, shared by the existing session starters."""
from __future__ import annotations

import os

from allocator_providers import model_twin
from oc_client import model_ref_str, parse_model_ref

# The live model A/B program [ap:58NKE4] still names 6.2 workers in its cast.
# The job's running-cast exception therefore requires a warning, not a refusal.
# Conversation view [ap:M6UPLV] already uses the 6.1 twins in rev 25.
WARNING_ONLY = True
OVERRIDE_HELP = "explicit experiment replay only (also OC_ALLOW_GPT62=1): allow a GPT-6.2 launch despite Dan's ruling"


def gpt61_twin(model: str | dict | None) -> str | None:
    """Return the older twin of an affected native or OpenRouter model, preserving tier and effort."""
    if not model:
        return None
    ref = parse_model_ref(model) if isinstance(model, str) else model
    twin = model_twin(ref)
    return model_ref_str(twin) if twin is not None else None


# @beacon[
#   id=oc-gpt62-guard@check_launch,
#   slice_labels=opc-basic,opc-claude-seats,opc-agents-prompts,
#   kind=ast,
#   comment=Check only a newly resolved GPT-6.2 launch on OpenAI or OpenRouter and name its exact older model twin plus hardcoded four-prefix agent twin (quick-sol62, sol62, quick-astra62, astra62); explicit replay flags or environment override it. Warn while WARNING_ONLY is true and otherwise refuse without touching existing sessions.,
# ]
def check_launch(model: str | dict | None, *, agent: str | None = None,
                 allow_gpt62: bool = False, environ=None) -> None:
    """Apply the one requested model ruling, never a running-session or availability policy."""
    twin = gpt61_twin(model)
    env = os.environ if environ is None else environ
    if twin is None or allow_gpt62 or env.get("OC_ALLOW_GPT62") == "1":
        return
    ref = parse_model_ref(model) if isinstance(model, str) else model
    agent_twin = None
    if agent:
        for old, new in (("quick-sol62", "quick-sol61"), ("sol62", "sol61"),
                         ("quick-astra62", "quick-astra"), ("astra62", "astra")):
            if agent == old or agent.startswith(old + "-"):
                agent_twin = new + agent[len(old):]
                break
    message = (
        f"GPT-6.2 launch {model_ref_str(ref)}: Dan, Manager-Session-330 [ap:TP7NN2], ruled "
        "\"We're not going to be using GPT-6.2 under any circumstances, for any role, period.\" "
        f"Use {twin}" + (f" (agent {agent_twin})" if agent_twin else "") +
        "; explicit experiment replay override: --allow-gpt62 or OC_ALLOW_GPT62=1."
    )
    if WARNING_ONLY:
        print("⚠️ " + message + " Warning only while the running model A/B [ap:58NKE4] retains a 6.2 cast.", flush=True)
    else:
        raise SystemExit("❌ " + message)
