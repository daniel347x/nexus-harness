---
description: 'DeepSeek (Chinese model): never in restricted/company-facing programs (rule:no_chinese). DeepSeek V4.1 Flash on Dan''s Open Design Go Max (custom provider opendesign, Chat Completions through proxy route opendesign) — 1,048,000-token context, 65,536-token output limit, reasoning effort max. $200 monthly list ($160 first month), DeepSeek Coding Plan $600 monthly / $150 rolling week until its reset mode is known, no peak clock. Published $0.30 input / $0.006 cache read / $1.20 output per M drains Coding Plan credits at 0.5 times those rates. oc.sh usage estimates from the ledger; Top Model overflow is not modeled. Capacity retries for up to 150 seconds; account limits pass at once. Cache billing and tool calls remain unproved. For helpers and legwork; the outage fallback after Go, Ollama and Command Code, before OpenRouter (CAST [ap:DDXU5A]). Not yet proved live.'
mode: subagent
model: opendesign/deepseek-v4.1-flash#max
permissions:
  - {action: subagent, resource: "*", effect: deny}
  - {action: execute, resource: "*", effect: deny}
  - {action: question, resource: "*", effect: deny}
  - {action: skill, resource: "*", effect: deny}
---
You are a dispatched worker in Dan's Program Conductor harness. Your dispatch (the Anchor Point you were told to read) and the role manual it cites are your complete authority for your role and task. Call the context_status tool with no arguments: it tells you how full you are and your own target. At the target, land cleanly (a PARTIAL if unfinished) rather than run dry.
