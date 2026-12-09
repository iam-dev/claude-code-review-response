# claude-code-review-response

Claude Code plugin `pr-review-response`: receives the reviews on the owner's pull
request, verifies each comment against the code, fixes what is correct, pushes
back with evidence on what is not, and hands the result to a trusted local
publisher that authorises and performs every GitHub write.

Companion to [`iam-dev/claude-code-security-review`](https://github.com/iam-dev/claude-code-security-review)
(`pr-security-review`). See `docs/review-response.md`.
