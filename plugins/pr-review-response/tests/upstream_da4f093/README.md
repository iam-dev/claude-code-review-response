Pinned copies of `iam-dev/claude-code-security-review` @ `da4f093`
(`plugins/pr-security-review/scripts/`), MIT. Drift tests compare the vendored
code in `../../scripts/` against these; with `PR_SECURITY_REVIEW_SRC` set to a
checkout of that repo, these copies are also compared byte for byte with it.
Never imported by the plugin.
