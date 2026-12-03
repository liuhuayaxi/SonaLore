// A visible answer gets its own bounded attempt. The chain allows up to four
// earlier providers to spend their answer-start budget (4 × 90 s + 420 s).
export const AI_TIMING = {
  firstText: 60000, primaryFirstText: 55000, backupFirstText: 75000,
  answerStart: 90000, stall: 45000, streamAttempt: 420000, total: 780000,
  nonStreamTotal: 300000, wholeResponse: 120000, stopPoll: 2000,
  leaseDuration: 60000, leaseHeartbeat: 15000,
};

// Pending history is separate from the renewable concurrency lease.
export const aiStale = () => AI_TIMING.total + 60000;

export function upstreamWatch(parent, deadline, { first, answerDeadline = Infinity }) {
  const controller = new AbortController();
  let timer = 0, reason = "";
  const started = Date.now(), startupDeadline = started + first;
  const arm = (ms, code, now = Date.now()) => {
    clearTimeout(timer);
    const hard = deadline - now, beforeAnswer = answerDeadline - now;
    const wait = Math.min(ms, hard, beforeAnswer);
    const why = wait === hard ? "total_timeout" : wait === beforeAnswer ? "first_text_timeout" : code;
    timer = setTimeout(() => {
      reason = why;
      controller.abort(new DOMException(why, "TimeoutError"));
    }, Math.max(0, wait));
  };
  arm(first, "first_text_timeout", started);
  return {
    signal: AbortSignal.any([parent, controller.signal]),
    get reason() { return reason; },
    progress(visible = false) {
      if (visible) answerDeadline = Infinity;
      const now = Date.now();
      const startupLeft = answerDeadline === Infinity ? 0 : startupDeadline - now;
      if (startupLeft > AI_TIMING.stall) arm(startupLeft, "first_text_timeout", now);
      else arm(AI_TIMING.stall, "stall_timeout", now);
    },
    extend(ms) {
      answerDeadline = Infinity;
      arm(ms, "first_text_timeout");
    },
    clear() { clearTimeout(timer); },
  };
}
