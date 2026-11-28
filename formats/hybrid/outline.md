# Format: hybrid (PR/FAQ + interface + evals)

Three parts: the story, the exact surface, and the checks.

## Sections

1. **Press release.** A headline and a few short paragraphs in plain customer language: who it is for, what they can now do, why it matters. No implementation detail.
2. **FAQ.** Questions a user and the team would ask, each with a direct answer: what they can count on, what the product does, what happens when something goes wrong, what constraints apply. Requirements carry a priority (must, should, could).
3. **Interface.** The exact surface: commands, flags, routes, schemas, file layouts, exit codes. Terse, no narrative.
4. **Appendix: evals.** A table of concrete cases: input, expected result, and the requirement each case checks.

## Guidance

- The press release persuades; the interface and evals are exact.
- Every eval case must be runnable as written.
