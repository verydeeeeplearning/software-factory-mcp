# Supervision and restart

The engine supervises one coding/verification stage through a separate controller process. This keeps CLI deadlines, bounded output, process cleanup, and cancellation alive when the engine exits unexpectedly. The controller supervisor is distinct from the untrusted coding CLI.

Each Run keeps `supervisors/<stage>/request.json`, immutable `identity.json`, child diagnostics, a cancellation marker, and an atomic `result.json`. The request digest binds the identity and result to the stage. Results are parsed through the registered worker schema; normal evidence, scope, history, tests and publication gates still apply.

Process identity combines PID with kernel birth identity: Windows creation FILETIME, Linux boot ID/start ticks, or Darwin's public `proc_bsdinfo` start timestamp. A PID alone is insufficient. Unknown identity, incomplete metadata, changed digests and PID reuse cannot authorize replay or arbitrary termination.

On restart the engine validates receipts, reconnects the same Run, retains its attempt, transfers ownership and increments its lease generation. An old controller's generation cannot save or publish a result. Completed coding/verification stages are replayed from their validated results rather than executed again. Current project policy/base/config and publication approval still gate the outcome.

Cancellation writes intent to the database and the stage cancellation marker. The supervisor terminates the CLI tree and writes its result after cleanup. Windows supervisors own a kill-on-close Job Object before creating children. Native Unix stages use their process group; production containment still requires the final container/platform gate.

If cleanup cannot be confirmed, the Run remains open and the Job is blocked. Resume and new dispatch cannot assume that an open uncertain execution has stopped. Preserve the directory and investigate the exact recorded process/receipt; do not clear attempt counters, use an unverified PID to kill a process, or fabricate a result marker.

Stage startup metadata has a five-second limit. CLI execution keeps its registered wall deadline. Reconnecting the engine does not restart the supervisor's CLI deadline. Raw stage output stays in controller state; only checksummed/redacted evidence is exposed through MCP.

Current evidence: native Windows observer/engine crash, same-Run reconnect, stale-generation rejection, one execution per counter, cancellation/cleanup, and changed PID/result receipt rejection. The pipeline crash test injects a test-only worker result and runs its real registered verifier. It does not establish successful live model editing. Actual Mac birth identity, UID separation, container containment and live publication crash windows remain pending.

Primary API references: [Apple's public process structure](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/sys/proc_info.h), [Linux process start ticks](https://man7.org/linux/man-pages/man5/proc_pid_stat.5.html). Windows uses the kernel process creation FILETIME through the installed OS API.
