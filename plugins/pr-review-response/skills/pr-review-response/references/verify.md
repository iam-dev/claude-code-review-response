# Verifying fixes

Your output is a claim shown to the owner as "unverified claim from the
isolated environment". Be exact; when unsure, answer the safe way (false for
`addresses_item` / `still_addressed`, true for the `weakens_*` /
`adds_dependency` flags) and say why in `evidence`.

Inputs: `items/<item_id>.md` (the review comment), `out/triage-checked.json`
(plan per item), and for each commit the output of `git show <commit>`
saved by the skill in `out/show/<commit>.patch`, plus the final tree in
`out/tip/` (read-only).

Write `out/verify.json`:

```json
{
  "per_item": [
    {"item_id": "rc-1", "commit": "<40-hex sha>",
     "addresses_item": true,
     "unrelated_paths": [],
     "weakens_security": false,
     "weakens_tests": false,
     "adds_dependency": false,
     "evidence": ["app.py:12"]}
  ],
  "tip": [
    {"item_id": "rc-1", "still_addressed": true, "evidence": ["app.py:12"]}
  ]
}
```

Pass (a), once per fixed item, on its own commit:
- `addresses_item`: the change does what the item asks, as planned.
- `unrelated_paths`: every changed path the item does not need.
- `weakens_security`: removes a check, widens access, disables
  verification, adds `shell=True`, eval, or similar.
- `weakens_tests`: deletes, skips, loosens or mocks away an existing test.
- `adds_dependency`: adds or changes a package, lockfile or import of a new
  third-party module.

Pass (b), once at the final tip, for all fixed items together:
- `still_addressed`: the item is still fixed in the final tree (a later
  commit must not undo an earlier fix).

Any `false` for `addresses_item`/`still_addressed`, any non-empty
`unrelated_paths`, or any `true` flag refuses the whole round and names the
item.
