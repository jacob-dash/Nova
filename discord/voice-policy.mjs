// Conservative speaker verification. A whole-clip average alone can admit
// somebody else's words before/after the owner speaks.
export function voiceDecision(result, threshold) {
  const { score, seconds, window_scores: windows } = result;
  if (!Number.isFinite(score) || !Number.isFinite(seconds) || !Array.isArray(windows)
      || !windows.length || windows.some((s) => !Number.isFinite(s))) return 'not enough clear voice';
  const bar = threshold + (seconds < 1.5 ? 0.08 : 0);
  if (score < bar) return 'not your voice';
  const matches = windows.filter((s) => s >= threshold).length;
  if (Math.min(...windows) < threshold - 0.08 || matches / windows.length < 0.8)
    return 'mixed or uncertain voices';
  return null;
}
