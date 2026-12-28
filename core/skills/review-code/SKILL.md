---
name: review-code
description: Look for bugs and regressions in the code and explain them with a concrete example.
---
Find out from the task which behavior is expected. Find it in the code and in the tests. If there is no test, say so.

Check one ordinary example and the boundary where the result changes. Look at empty input, the sign and the units if they matter. Tell a bug you have found from a guess. Do not say that a test has run if you have only seen its source.

For every confirmed problem give the path, the function, the input, the expected and the real result. Begin with the most important one. If the user has asked only for a review, change nothing. If they ask for a fix, make one replacement that can be checked. If there are no confirmed bugs, name briefly what has not been checked.
