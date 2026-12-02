# Task 3 — External LexGuard benchmark runner and CLI

## Status

Complete. Commit `2d91614` on top of `ab9e437` adds `lexguard_bench/http_client.py`, `lexguard_bench/runner.py`, `lexguard_bench/cli.py`, and `lexguard_bench/tests/test_runner.py`. The implementation and self-review ran in `D:\lexguard` without subagents. The commit contains only those four files.

## Behavior and interface decisions

- The standard-library HTTP client posts text and operator inputs to `/api/contracts/text`, polls `/api/jobs/{job_id}` and handles the documented `complete` and `failed` states. Optional `/events` replay runs after terminal polling and uses a separate budget of up to two seconds. It contributes metadata without extending the recorded latency.
- Each batch runs serially in manifest order. All warm-up passes precede all measured passes. Each invocation creates one run ID, with one-based repetition numbers within each phase. The observation list preserves execution order for Task 2's cold/warm inference.
- Client latency spans HTTP submission through terminal status detection. A single per-job timeout budget covers both submission and polling. Terminal failures and transport errors retain elapsed client time and a fixed failure category. The CLI continues the batch, writes both artifacts and returns exit code 1 when any live attempt fails. A dry run validates inputs, performs zero HTTP requests and exports planned observations with null timings.
- The runner parses allowlisted stage durations, clause counts, and specialist statuses from structured response and SSE fields. Explicit terminal fields take precedence. The JSON envelope describes timing availability and counts missing stage values. Current LexGuard progress has no numeric stage durations, so its stage timings are expected to be unavailable. Completed jobs retain their individual specialist availability statuses.
- The canonical JSON artifact is `raw.json`, as named in the approved artifact design and the Task 4 CLI input. The Task 3 plan step's `observations.json` wording refers to the same observation export. The envelope has `schema_version`, `metadata`, and `observations`. Each record can be deserialized with Task 1's `Observation.from_json` and passed directly to Task 2's `summarize`; the CSV uses the same fields.
- Observation metadata records a sanitized API hostname, client OS/Python, provider label, UTC time, repetition and corpus digest. The batch envelope adds client CPU, logical CPU count, RAM and best-effort NVIDIA GPU/CUDA metadata. Hardware describes the machine running the benchmark client. Revision, fixture version and graph readiness are captured only when returned as structured result metadata. The current result does not expose a model version or fixture revision.

## TDD and verification

| Check | Result |
| --- | --- |
| RED · `.venv\Scripts\python.exe -m pytest lexguard_bench/tests/test_runner.py -v` | 10 expected failures for missing Task 3 modules. Full output in `task-3-red.log`. |
| First implementation pass | Nine passed and one failed because the fixture supplied valid stage timing on a failed job. The final assertion verifies that partial timing survives a terminal failure, and the fixture now sends the corresponding `failed` SSE event. A disconnect case was also added. |
| GREEN · `.venv\Scripts\python.exe -m pytest lexguard_bench/tests/test_runner.py -v` | 11 passed. Full output in `task-3-green.log`. |
| Full suite · `.venv\Scripts\python.exe -m pytest lexguard_bench -q` | 122 passed. Full output in `task-3-full-suite.log`. |
| Module CLI smoke | `python -m lexguard_bench.cli run` with the bundled manifest, `ollama-cpu`, `--repeats 2 --warmups 1 --dry-run` exited 0 and wrote six observations in `raw.json` and `observations.csv`. |
| Git whitespace and scope | `git diff --cached --check` passed. The staged file list contained the four Task 3 files. |

## Self-review

- Checked the POST field names, comma-delimited additional entities, job state vocabulary, result shape, and SSE framing against the current API. Network coverage uses a local fake HTTP server with terminal polling, a disconnect, an HTTP error, a redirect, timeout, malformed progress, absent SSE, and delayed SSE.
- Traced export and console output from the submission and response paths. Payload text, report paths, raw API errors, raw URLs, and arbitrary event names never enter an observation. Redirects and ambient proxies are disabled for benchmark requests. The tests assert that simulated sensitive text stays out of both artifact formats and progress output.
- Checked that raw records round-trip through the Task 1 schema and that Task 2 counts four measured samples for the two-pass test. Warm-ups and failed rows remain in execution order for downstream availability analysis.
- Live LexGuard, Ollama, Groq, Neo4j, and attached NVIDIA hardware were outside the verification run. Polling adds up to one poll interval of detection delay under ordinary responsiveness. A timed-out client does not cancel a queued or running server job. The transport uses standard-library socket timeouts, so an individual blocking read or resolver call can exceed the remaining monotonic budget before control returns to the client.

## Fix round 1

Commit `a4f5e40` addresses all five review findings. It supersedes the blocking-transport limitation described in the initial self-review.

1. HTTP exchanges now run under an outer monotonic deadline covering resolution, connection, request writes, response headers, and response reads. At expiry, the caller returns a sanitized timeout and interrupts any connected socket. A daemon worker may finish a blocked OS resolver call later, but checks the deadline before sending the request. The fake server sends a header byte every 20 ms for roughly 1.3 seconds. With a 200 ms timeout, the regression test requires a timeout category and a return within 600 ms.
2. A warm-up timeout stops the batch after recording the failed attempt. The runner preserves completed and failed attempts in both artifacts and writes `stop_reason: unresolved_warmup_timeout` in `raw.json`. Tests cover a timeout during polling with a known job ID and a timeout while awaiting the submission response. In both cases, there is exactly one POST and zero measured attempts. A warm-up can continue on the server after the benchmark stops.
3. The CLI replaces argparse-generated diagnostics with a fixed usage message and emits fixed text for configuration and corpus validation. Regression tests cover credential-bearing tokens, bad numeric arguments, malformed options, and a manifest-controlled case ID in a validation error.
4. Windows CPU metadata uses a controlled architecture label from an allowlist. Fallback metadata uses the same allowlist on other platforms. Tests inject a sentinel into `PROCESSOR_IDENTIFIER` and check both an AMD64 host and an unrecognized architecture.
5. `run_profile` now validates the three profile names before touching the corpus or output directory. Direct calls with an unsupported profile are tested in live and dry-run modes. The CLI uses the same supported profile list.

| Verification | Result |
| --- | --- |
| RED · `.venv\Scripts\python.exe -m pytest lexguard_bench/tests/test_runner.py -v` | 12 failed and 12 passed, reproducing all five findings. The malformed-option case already passed. See `task-3-fix-1-red.log`. |
| GREEN · `.venv\Scripts\python.exe -m pytest lexguard_bench/tests/test_runner.py -v` | 24 passed. See `task-3-fix-1-green.log`. |
| Full benchmark suite · `.venv\Scripts\python.exe -m pytest lexguard_bench -q` | 135 passed. See `task-3-fix-1-full-suite.log`. |
| CLI dry-run smoke | One warm-up pass and one measured pass planned four observations, wrote both artifacts, and exited 0. |
| Commit scope and whitespace | `git diff --cached --check` passed. The fix commit contains the three benchmark modules and the runner test file. |

The HTTP regression tests use loopback HTTP. Live LexGuard profiles and HTTPS remain unverified by this round.

## Fix round 2

Commit `a6ac92f` updates the HTTP client, runner, and runner tests.

- Response reading and decoding now share the worker's original monotonic deadline. Slow valid and malformed JSON both return a timeout, with deadline expiry taking precedence over decode errors. The focused tests exercise a dripping poll body and decoders delayed by 900 ms against a 200 ms deadline, requiring return within 600 ms. A worker already decoding can finish after the caller times out. The Python thread provides no process-level preemption of a decoder that holds the GIL.
- The runner stops when a job may still be active, including when a poll fails or the submission response is lost or malformed. A completed response must contain a result object. Any returned job ID must match the polled job. Tests preserve an earlier completed warm-up and the unresolved attempt in both artifacts, with zero measured submissions. The stop metadata records the phase and failure category. The same stop rule applies to unresolved measured attempts.
- The HTTP client supplies port 80 or 443 explicitly for IPv6 URLs without a port, preserving the unbracketed address for the socket and the bracketed HTTP Host header. Credential-bearing and scoped URLs remain rejected by the profile validator with sanitized messages. The HTTPS test verifies the target port and safe connection failure with a simulated socket. Live HTTPS remains unverified.

| Verification | Result |
| --- | --- |
| RED · `.venv\Scripts\python.exe -m pytest lexguard_bench/tests/test_runner.py -v` | 8 failed and 27 passed. See `task-3-fix-2-red.log`. |
| GREEN · `.venv\Scripts\python.exe -m pytest lexguard_bench/tests/test_runner.py -v` | 35 passed. See `task-3-fix-2-green.log`. |
| Full suite · `.venv\Scripts\python.exe -m pytest lexguard_bench -q` | 146 passed. See `task-3-fix-2-full-suite.log`. |

## Fix round 3

Commit `6c82277` contains the three scoped benchmark changes.

- Replaced whole-document native JSON parsing for responses larger than 8 KiB with incremental container and string parsing. The existing HTTP worker checks the same monotonic deadline at each value and while scanning string or whitespace windows of at most 8,192 characters. Small documents and bounded scalar tokens still use the standard library decoder. An oversized numeric token is rejected as malformed. The existing 32 MiB HTTP body and 4 MiB event-stream limits bound the bulk text and string copies. This design avoids an uninterruptible whole-document native JSON parse. It does not provide OS-level hard preemption for memory copies or thread scheduling.
- The regression targets a valid 16 MB response containing two million small JSON objects. The original client took about 494 ms to report a 50 ms timeout on this machine. The regression requires the timeout category and return in under 300 ms. A success case verifies nested fields, numeric and Boolean values, and a long escaped Unicode string on the incremental path. Existing heartbeat, body, malformed-decode, and IPv6 cases remain in the focused suite.
- Any submission failure without a confirmed job outcome is now treated as unresolved, including an HTTP error without a job ID. The batch records the failure and stops, with both artifact files preserved. Tests simulate HTTP 408, 502, and 504 and check that only the warm-up POST occurred, the raw batch records `unresolved_warmup_http_error`, and the response detail stays out of the results.

| Check | Exact command | Output |
| --- | --- | --- |
| RED | `.venv\Scripts\python.exe -m pytest lexguard_bench/tests/test_runner.py -k 'native_large_json or large_json_preserves or ambiguous_http_submission' -v` | `4 failed, 1 passed, 35 deselected in 1.30s` (`task-3-fix-3-red.log`) |
| Covering GREEN | `.venv\Scripts\python.exe -m pytest lexguard_bench/tests/test_runner.py -k 'native_large_json or large_json_preserves or ambiguous_http_submission' -v` | `5 passed, 35 deselected in 0.65s` (`task-3-fix-3-covering.log`) |
| Focused suite | `.venv\Scripts\python.exe -m pytest lexguard_bench/tests/test_runner.py -v` | `40 passed in 5.41s` (`task-3-fix-3-green.log`) |
| Full benchmark suite | `.venv\Scripts\python.exe -m pytest lexguard_bench -q` | `151 passed in 5.63s` (`task-3-fix-3-full-suite.log`) |
| Scope and whitespace | `git diff --check -- lexguard_bench` | Exit 0. The change is limited to the HTTP client, benchmark runner, and runner tests. |

## Fix round 4 of 5 — native large-response JSON decoding

Base commit: `6c82277`. This round replaces the large-response parser in `lexguard_bench/http_client.py` and adds regressions in `lexguard_bench/tests/test_runner.py`. The existing ambiguous-submission stopping behavior is retained without changing the runner. This report is included with the two code/test files in the fix commit; evidence logs remain local under this directory.

### Cause and correction

- Round 3 rejected numeric tokens longer than 8 KiB and used two Python calls per container level. Valid long fractional/exponent tokens and 600-level arrays therefore failed, although native `json.loads` accepts them. Polling returned `invalid_response`; SSE silently discarded otherwise valid events. Eight new loopback HTTP/SSE cases reproduced those failures before the production change.
- Responses larger than 8 KiB now use native `json.loads` in an isolated Python subprocess. Startup, pipe transfer, decoding, and reconstruction share the original HTTP deadline. The subprocess receives response content only through stdin, suppresses stderr, writes no temporary files, and uses a hidden window on Windows. Python's configured integer-digit limit is forwarded; native JSON syntax, numeric semantics, byte encodings, and recursion limits apply, without the custom token-length or recursive-parser restrictions. Small responses retain bounded native decoding in the existing worker.
- The child serializes the decoded value with pickle protocol 4. Its recursion limit is increased only after JSON decoding so serialization does not impose a shallower limit. The parent reconstructs the trusted child's result using the standard library's iterative Python `pickle._Unpickler`, with a deadline check before every opcode and class loading disabled. Native whole-document unpickling is deliberately avoided because it could again hold the GIL past the deadline. A separate regression exercises timeout during reconstruction of 200,000 objects.
- Subprocess timeout is sanitized as `timeout`; the exchange worker kills and reaps an unfinished child. A real sleeping-child test verifies caller return within 600 ms for a 200 ms budget and child termination within the subsequent one-second wait. Process startup and abnormal-exit failures use the existing allowlisted `unavailable` category. Malformed JSON retains `invalid_response` for polling and is skipped in optional SSE. Existing HTTP 408/502/504 submission tests still verify one warm-up POST, zero measured submissions, preserved artifacts, and sanitized output.

### Regression RED and covering GREEN

Environment: Windows, Python 3.14.2, pytest 9.0.3, repository `.venv`, working directory `D:\lexguard`.

| Check | Exact command | Exact result |
| --- | --- | --- |
| RED, before production change | `.venv/Scripts/python.exe -m pytest lexguard_bench/tests/test_runner.py -k 'long_numeric_tokens or native_supported_nesting' -v --tb=short` | Exit 1; `8 failed, 40 deselected in 0.83s`. Log: `task-3-fix-4-red.log`. |
| Initial covering GREEN | `.venv/Scripts/python.exe -m pytest lexguard_bench/tests/test_runner.py -k 'large_json or long_numeric_tokens or native_supported_nesting or ambiguous_http_submission' -v --tb=short` | Exit 0; `13 passed, 35 deselected in 1.56s`. Log: `task-3-fix-4-covering.log`. Further lifecycle/encoding/error tests were then added. |

### Focused lexguard_bench runner tests

Command: `.venv/Scripts/python.exe -m pytest lexguard_bench/tests/test_runner.py -v --tb=short`

Result: exit 0; **`57 passed in 7.49s`**. Log: `task-3-fix-4-green.log`.

Coverage includes 10,000-digit fractional/exponent/overflow tokens and 600-level nested arrays through both HTTP polling and SSE; UTF-8 BOM, UTF-16, and UTF-32 responses; malformed large polling/SSE responses; child cleanup; process startup/exit sanitization; and deadline-aware result reconstruction. The existing real native-work regression still requires a 16 MB/two-million-object response to time out within 300 ms on a 50 ms budget. Existing slow-header/body/decode and ambiguous-submission tests all pass.

### Full lexguard_bench tests

Command: `.venv/Scripts/python.exe -m pytest lexguard_bench -q`

Result: exit 0; **`168 passed in 8.44s`**. Log: `task-3-fix-4-full-suite.log`.

### Static checks, scope, and remaining limits

- `.venv/Scripts/python.exe -m py_compile lexguard_bench/http_client.py lexguard_bench/tests/test_runner.py`: exit 0.
- `git diff --check -- lexguard_bench/http_client.py lexguard_bench/tests/test_runner.py`: exit 0; Git emitted only its existing LF-to-CRLF conversion notice for the test file.
- Self-reviewed the full scoped diff, child lifecycle, pipe-only data transfer, native encoding semantics, reconstruction deadline, and failure-category compatibility. No subagent tool was available. No unrelated task files were edited or staged.
- Process startup and IPC add client-side latency for large responses; that work intentionally consumes the same budget. The Python unpickler is a private standard-library implementation dependency, verified here on Python 3.14.2; other Python versions/platforms were not exercised. Native integer/depth limits and the existing 32 MiB response/4 MiB SSE limits remain. The caller deadline is protected from whole-document native parsing, but OS scheduling and bounded byte/string copies are not real-time guarantees. Child teardown occurs in the exchange worker. Live LexGuard/model services were not required or tested; verification used loopback HTTP and isolated transport/IPC regressions.
