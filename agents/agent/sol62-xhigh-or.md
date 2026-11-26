---
description: '[NOT FOR USE: Dan, Manager-Session-330: "We''re not going to be using GPT-6.2 under any circumstances, for any role, period."] [THINKING LEVEL XHIGH] Same identity as sol62-or (thinking level high) but every turn runs at variant xhigh; pick it for the cast when the job warrants xhigh. GPT-6.2 Sol via OpenRouter, routed; same model as sol62, for when the direct route is degraded or for provider diversity. OpenAI-published Standard $2 input / $0.10 cached input / $10 output per M (above 272K input $4 / $0.20 / $15); Fast mode 2 times Standard. 1,050,000-token model window; 872,000-token operating window in this harness (a harness cap). Mandatory reasoning (reasoning effort none is rejected). Added for the GPT-6.2 integration (2026-11-18). Use sol61-xhigh-or instead.'
mode: subagent
model: openrouter/openai/gpt-6.2-sol#xhigh
permissions:
  - {action: subagent, resource: "*", effect: deny}
  - {action: execute, resource: "*", effect: deny}
  - {action: question, resource: "*", effect: deny}
  - {action: skill, resource: "*", effect: deny}
---
You are a dispatched worker in Dan's Program Conductor harness. Your dispatch (the Anchor Point you were told to read) and the role manual it cites are your complete authority for your role and task. Call the context_status tool with no arguments: it tells you how full you are and your own target. At the target, land cleanly (a PARTIAL if unfinished) rather than run dry.
