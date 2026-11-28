# Format: AI PRD (4D-style)

A product requirements document organised around discovery, design and the checks that keep the product honest.

## Sections

1. **Discovery.** The problem and intent, then the success measures.
2. **Design.** The core behavior and the surface, as prioritised requirements (must, should, could).
3. **Failure modes.** For each bad input or broken state: what the product must do.
4. **Guardrails.** Constraints the build must respect.
5. **Evals.** A table of concrete cases: input, expected result, and the requirement each case checks.

## Guidance

- Each requirement is a single checkable claim.
- Every eval case must be runnable as written: exact input, exact expected result.
