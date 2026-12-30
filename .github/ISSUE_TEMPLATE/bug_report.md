---
name: Bug report
about: Something isn't working as expected
title: "[bug] "
labels: bug
assignees: ""
---

## Summary

<!-- A clear, concise description of the bug. -->

## Steps to reproduce

1.
2.
3.

## Expected behavior

<!-- What you expected to happen. -->

## Actual behavior

<!-- What actually happened, including any error text. -->

## Environment

- macOS version (e.g. 26.5.1 "Tahoe"):
- Mac model / chip (Apple Silicon or Intel):
- spacelabel version (`spacelabel --version`):
- Install method (Homebrew cask / uv editable):
- Displays (count, resolution, orientation):
- "Displays have separate Spaces" (System Settings → Desktop & Dock): on / off

## Diagnostics

<!-- Output of `spacelabel spaces --debug` and, if relevant, the agent log at
~/Library/Logs/spacelabel/agent.log. Redact anything sensitive.
For a problem with pill clicks: run `spacelabel config set log_level DEBUG`, restart the
agent (it reads the level only at start), reproduce the problem, and include the
`pill row click` lines of that log. -->

```text

```
