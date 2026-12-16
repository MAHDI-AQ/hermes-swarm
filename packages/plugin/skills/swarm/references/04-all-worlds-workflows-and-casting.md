# All-Worlds Workflows, Domain Casting & Non-Code Packets

The same swarm engine serves code, documents, research, spreadsheets, design and folderless topic spaces. Match the seat and packet to the medium:

- Non-code/folderless scopes must not mention git, branches, worktrees, pytest or commits in worker packets. Describe the deliverable in the user's domain terms (draft, workbook, brief, script, deck).
- Use `.swarm/workflows/*.yaml` to encode repeatable procedures (codemod, db-migration, debug-bisect, fix-ci, perf-bench, sre-incident, ssh-devbox-loop). `/swarm save-workflow` exports the current run.
- Casting Director roles (`researcher`, `strategist`, `architect`, `designer`, `documenter`, `editor`, `synthesizer`, `critic`, `verifier`, `breaker`) are passed through `hive_spawn(name='...', role='...', brief='...')`; never call a role as a tool.
- Folderless work opens a Topic Space instead of writing into an unrelated directory. Promote it to a Named Space when the work becomes durable.
- For document/spreadsheet deliverables, put the output contract (file name, structure, audience, length, numeric checks) in the brief and schedule an independent judge pass.
- Use `blind_round: true` on councils or estimates when peer opinions must not anchor each other; report the median and protected dissent.

Anti-patterns: one giant worker prompt for a mixed code+prose job; letting a single author judge their own workbook or report; inventing domain jargon the human never used.
