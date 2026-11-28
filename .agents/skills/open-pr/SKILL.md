---
name: open-pr
description: Open or update a pydantic-djmodel GitHub pull request from xmnlab against upstream main. Use when asked to submit changes or continue work on an existing pull request.
---

# Submit a focused pull request

1. Check the working tree and verify the remotes. The upstream is
   `hiperhealth/pydantic-djmodel`, and the fork is `xmnlab/pydantic-djmodel`.
2. For a new PR, fetch upstream and start a topic branch from `upstream/main`.
   For an existing PR, confirm its head and base and continue on its fork
   branch.
3. Review the full diff against the upstream base and run checks appropriate to
   the change. Use a Conventional Commit title and describe the outcome,
   verification, and relevant limitations. Link the tracking issue if one exists.
4. Push to the fork and open or update the upstream PR as requested. Verify the
   resulting head and base, then report its link and check status.

Keep publishing, merging, and release tagging separate from submitting a PR.
