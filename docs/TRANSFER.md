# Transfer across four projects

The submissions passed independent checks in **12 of 12 runs**. The agent stopped normally in **12**. The harness verified the final state in **0**, and the host recovery copy matched the submitted target in **12**.

Each mode received the same four tasks. The 12 runs cover four projects with three configurations each.

## Results by mode

| Mode | Hidden pass | Normal stop | Verified | Saved match | Total seconds | Median seconds | Tokens |
|---|---:|---:|---:|---:|---:|---:|---:|
| Baseline | 4/4 | 4/4 | 0/4 | 4/4 | 74.31 | 16.50 | 15,660 |
| Reduced | 4/4 | 4/4 | 0/4 | 4/4 | 68.56 | 14.10 | 14,100 |
| Candidate | 4/4 | 4/4 | 0/4 | 4/4 | 70.41 | 15.77 | 13,893 |

Hidden passes without final verification totaled **12**. Verified submissions that failed hidden checks totaled **0**. The emergency time limit was reached in **0** runs.

## Individual runs

| Project | Mode | Hidden pass | Normal stop | Verified | Saved match | Wall seconds | Tokens |
|---|---|---:|---:|---:|---:|---:|---:|
| Rust positions | Baseline | Yes | Yes | No | Yes | 26.81 | 6,010 |
| Rust positions | Reduced | Yes | Yes | No | Yes | 27.97 | 5,653 |
| Rust positions | Candidate | Yes | Yes | No | Yes | 27.69 | 5,186 |
| Lua state | Baseline | Yes | Yes | No | Yes | 16.44 | 3,114 |
| Lua state | Reduced | Yes | Yes | No | Yes | 12.39 | 2,477 |
| Lua state | Candidate | Yes | Yes | No | Yes | 15.05 | 2,964 |
| SQLite report | Baseline | Yes | Yes | No | Yes | 16.56 | 3,194 |
| SQLite report | Reduced | Yes | Yes | No | Yes | 15.38 | 3,467 |
| SQLite report | Candidate | Yes | Yes | No | Yes | 16.48 | 3,194 |
| CSV schedule | Baseline | Yes | Yes | No | Yes | 14.50 | 3,342 |
| CSV schedule | Reduced | Yes | Yes | No | Yes | 12.83 | 2,503 |
| CSV schedule | Candidate | Yes | Yes | No | Yes | 11.19 | 2,549 |

## Reading the measurements

* **Hidden pass** requires every independent behavioral check and preservation of the required inputs. The agent could not see the external checks during generation. Grading ran in fresh offline containers after all sessions ended.
* **Normal stop** requires a voluntary stop, successful client exit and a clean end event before the cutoff. A timed-out submission can still pass functional checks.
* **Verified** requires a checked iteration and no outstanding uncertainty at the last recorded finish. This common rule covers both client generations. A missing finish counts as unverified. Local checks can miss requirements or use a test format the harness does not recognize.
* **Saved match** compares the SHA-256 of the submitted target with the copy in the final host checkpoint. A missing file counts as a mismatch. This comparison covers one target per project. It does not establish that a restored project can run.
* **Wall seconds** include client container startup, inference, tools and checkpoint acknowledgments. Model loading, relay setup and independent grading are excluded. **Tokens** sum the client’s reported output tokens across turns.

## Experimental setup

* **Baseline** uses the previous protected Linux client and its original resources.
* **Reduced** uses the candidate with the Lua keeper disabled. This removes both its initial instruction and its later reminders.
* **Candidate** uses the new Linux client and all its resources. Only the keeper differs between Reduced and Candidate.

All configurations kept the Docker sandbox, the Lua command guard, Rust protection and host-acknowledged checkpoints. Each trial started with an isolated working directory and home. The optional model-based risk reviewer was disabled because this setup uses a Docker relay and the reviewer requires loopback.

The runs used Muse Glimmer 1.5 through QEngine with INT4 target and assistant, DFlash2, no steering, `xhigh` effort, temperature 1, top-p 0.95 and top-k 64. The emergency cutoff was 240 seconds per run. The order of modes rotated across tasks. The relay assigned matching per-turn seeds to the three modes within each project.

The four projects covered UTF-8 text positions in Rust, time-dependent state under two Lua runtimes, SQLite reporting and a CSV schedule where writing software was optional.

An independent second grading pass reproduced all 12 recorded acceptance results.

## Limits

Each combination ran once. Task difficulty, tool output and model sampling can affect both quality and timing. One inference process served the series, so prefix caching may influence later runs. The baseline comparison changes both code and resources. These measurements do not isolate a single change, establish a speed ranking or reproduce a published model benchmark.

Frozen task and grader manifest SHA-256 — `a652c9aaefc0748928706ab3b07435598bed6ff2efe2916e570af93d69806646`.
