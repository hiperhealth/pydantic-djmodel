---
name: minimal-change
description: Scope a pydantic-djmodel fix, feature, or review to the smallest complete change. Use when planning implementation or reviewing a diff for unrelated changes.
---

# Keep changes focused

1. Describe the requested observable outcome. Locate the code, callers, and
   current test that exercise it.
2. Prefer the existing model factory, field mapping, fixtures, and tooling.
   Add an abstraction or dependency when the requested behavior needs it.
3. Preserve behavior outside the requested change. If a public import, field
   mapping, or storage contract changes, update affected callers and the
   existing usage or upgrade guidance.
4. Run the nearest existing check and add coverage for a distinct regression
   when existing tests miss it.
5. Read the final diff against the goal. Keep another contributor's changes
   intact and remove incidental edits introduced during your own work.

Keep Conda and Poetry as the project toolchain. For field or schema changes,
use [django-model-conversion](../django-model-conversion/SKILL.md).
