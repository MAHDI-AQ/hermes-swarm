# Multi-Subsystem Engineering Blueprint

Use this declarative multi-wave blueprint for large codebases with multiple independent subsystems.

## Recommended Posture

- `posture`: `strict`
- `pattern`: `custom` (explicit `depends_on` waves)

## Wave Layout

1. **Wave 0 — Shared Contracts (`wave=0`)**
   - Freeze shared interfaces, schemas, headers, and exported types first.
   - Integrate Wave 0 cleanly onto `HEAD` before dispatching Wave 1.
2. **Wave 1 — Parallel Subsystem Slices (`wave=1`, `depends_on: ["contracts"]`)**
   - Assign disjoint `owned_paths` per subsystem directory.
   - Mark shared contracts and binary assets in `read_only_paths`.
3. **Wave 2 — Verification & Integration (`wave=2`, `role: "verifier"`)**
   - Run full integration test suites and check cross-subsystem behavior.
   - Use blinded verifier context against frozen Turn-0 acceptance criteria.
4. **Conflict Recovery**
   - Keep `emit_refinery=true` on `swarm_integrate` so any unexpected overlap emits a single-shot `refinery` packet without polluting `HEAD`.
