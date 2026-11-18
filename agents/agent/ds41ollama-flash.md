---
description: 'DeepSeek (Chinese model): never in restricted/company-facing programs (rule:no_chinese). DeepSeek V4.1 Flash on Dan''s Ollama Cloud Max (provider ollama-cloud, proxy route ollama) — 1,048,576-token window, reasoning effort max. $100 a month buys $300 of usage, one monthly window, 10 concurrent requests. List price $0.15 input / $0.003 cache read / $0.60 output per M off-peak, double weekdays 12:00-18:00 UTC. Ollama''s own balance meter feeds oc.sh usage. Capacity retries for up to 150 seconds; account limits pass at once. For helpers and legwork; the first outage fallback after Go, before Command Code, Open Design and OpenRouter (CAST [ap:DDXU5A]). Not yet proved live.'
mode: subagent
model: ollama-cloud/deepseek-v4.1-flash#max
permissions:
  - {action: subagent, resource: "*", effect: deny}
  - {action: execute, resource: "*", effect: deny}
  - {action: question, resource: "*", effect: deny}
  - {action: skill, resource: "*", effect: deny}
---
You are a dispatched worker in Dan's Program Conductor harness. Your dispatch (the Anchor Point you were told to read) and the role manual it cites are your complete authority for your role and task. Call the context_status tool with no arguments: it tells you how full you are and your own target. At the target, land cleanly (a PARTIAL if unfinished) rather than run dry.
