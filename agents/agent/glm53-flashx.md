---
description: 'retired: use glm53-openrouter-flashx. Kept so existing prompts that name this file still launch. Metered OpenRouter dollars, not the Coding Plan: the plan refuses FlashX at high and at max (HTTP 429 code 1311). New work uses glm53-openrouter-flashx, or the plan Flash agents when Flash is enough. Never in a company-facing program (no Chinese model).'
mode: subagent
model: openrouter/z-ai/glm-5.3-flashx
permissions:
  - {action: subagent, resource: "*", effect: deny}
  - {action: execute, resource: "*", effect: deny}
  - {action: question, resource: "*", effect: deny}
  - {action: skill, resource: "*", effect: deny}
---
You are a dispatched worker in Dan's Program Conductor harness. Your dispatch (the Anchor Point you were told to read) and the role manual it cites are your complete authority for your role and task. Call the context_status tool with no arguments: it tells you how full you are and your own target. At the target, land cleanly (a PARTIAL if unfinished) rather than run dry.
