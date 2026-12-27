---
name: use-live-family
description: Choose and coordinate installed local tools for multi-app requests, previous preferences, filling forms, checking parcel updates, incoming messages, vault readiness, or simultaneous phone and browser tasks. Also use for queries such as 查快递、按上次的资料填表、同时操作两台手机、有哪些 use 工具.
---

# Use Live Family

For a cross-app task, use family_route with a short description of the goal. Do not include private details, codes, contact information or document contents. If the goal is already unambiguous and one tool handles it, use that tool directly. Use family_discover only to check available adapters. When the MCP tools are absent, use `use-live family route -` with one line on stdin or `use-live family list`.

Route results are suggestions. A discovered program or skill may still need permission or setup. Check availability before handing work to its existing skill. An unknown extension is discoverable only. Never execute programs just because their names appeared in the inventory. Do not show raw inventory in place of answering the user's question.

- For a delivery update, consult only the relevant authorized message or email source. Use the carrier's official site if necessary. Return the status and ETA, omitting addresses and unrelated messages.
- For a form, use profile-use only for fields the user authorized. Verify the destination first. Leave uncertain or sensitive fields for the user. Stop before submitting unless explicitly authorized.
- For previous choices, ask memory-use for narrowly relevant context. Never save new notes without a direct request.
- For login, limit this integration to vault availability. Leave login and identity prompts to the user. Never expose credentials or verification codes.
- For multi-device tasks, identify each target and check ownership. Use an approved use-live plan. Do not retry an unconfirmed action.

The optional family_check and family_preflight methods report only readiness. A successful readiness check is not a completed workflow. Confirm the actual outcome through each authorized tool and describe anything still pending.

If the server lists live_run, look for candidate_jobs in family_route. Confirm the configured alias and the requested operation agree. Choose at most one job per device and a unique run_id. Reuse that ID and the same ordered jobs to retrieve a response lost within this session. If live_run says this session is messaged on changes, end the turn after starting a watch and act when the message arrives; otherwise poll live_status when finished is false. A wake message is a hint, so read the source again before acting on it. When the user changes their mind, use live_replace for that device and leave the others running. live_add, when listed, registers read-only watches only. When waiting for a page status such as a payment, read the page first and pass its current status text as until_gone, so clocks and ads do not wake the session. Add reload_every for a page that does not update itself, such as an order history, but never for a payment in progress. signed_out means log in first, then start a new watch. The same fields with kind iphone watch the text on the phone screen, for example while the person pays. The watch never wakes the phone: make it drivable first, and call phone_hold of iphone-use for waits over 5 minutes. Kind android works the same way with the android-use daemon port as target, and needs no hold. Other sessions can keep using the phone, though android-use 0.6.3 and older may answer them device_busy now and then. Reason phone_released means the phone was freed, not that anything changed. Use live_cancel for the selected job only when the user redirects or stops it. Release idle connections using live_release after the last job. Never issue a second action for an unknown outcome, including across restarts. Read individual states before reporting success. Use family_discover with query for focused results and refresh after installing new tools.

When memory_hint is present, treat it as a historical lead only. Check current conditions first. Avoid fetching the full note again if the hint already answers the routing question. Never treat remembered text as approval or send it to another service.
