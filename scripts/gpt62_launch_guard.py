"""Dan's GPT-6.2 launch ruling, shared by the existing session starters."""
from __future__ import annotations

import os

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
    provider, name = ref.get("providerID"), ref.get("id") or ""
    prefix = "openai/" if provider == "openrouter" else ""
    if provider not in ("openai", "openrouter") or not name.startswith(prefix + "gpt-6.2-"):
        return None
    family = name.removeprefix(prefix).removeprefix("gpt-6.2-")
    # GPT-6 Astra is the installed Astra twin; there is no GPT-6.1 Astra.
    twin = "gpt-6-astra" + family[len("astra"):] if family.startswith("astra") else "gpt-6.1-" + family
    return model_ref_str({**ref, "id": prefix + twin})


# @beacon[
#   id=oc-gpt62-guard@check_launch,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Check only a newly resolved GPT-6.2 launch on OpenAI or OpenRouter and name its exact older twin; explicit replay flags or environment override it. Warn while the running A/B cast still names 6.2 seats and otherwise refuse without touching existing sessions.,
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
