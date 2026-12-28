---
name: fix-bug
description: Find the cause of a bug that can be reproduced, make the smallest fix and check it.
---
Read the contract and existing tests. Choose a small input that distinguishes the bug from correct behavior. Derive the expected result from the requirement independently of the code.

If asked to add a regression test, write it before changing the implementation. When allowed, run it alone on the original code, keeping the full summary and exit status. Verify a precise assertion fails for the reported reason. Investigate unexpected exceptions and discovery errors before proceeding. If valid input triggers an exception instead of the required result, assert the contract explicitly and report that exception as a test failure. Keep expected exception types precise. Never weaken a test to pass.

Make the smallest repair that covers the contract. Rerun the same regression and the relevant existing suite on the final code. If the original is no longer available, leave the user's changes in place and state which comparison is missing. Never reset the working tree for this check.

Once verified, finish. Briefly report the cause, fix, checks and any remaining limitation. Distinguish a build or syntax check from a test run.
