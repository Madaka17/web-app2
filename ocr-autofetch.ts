// Decides whether `npm run dev` should download the floor-plan OCR model
// (ml/fetch_ocr.py) before the model API starts. OCR is on by default, so this runs unless
// PLAN_OCR_HINTS=0 (opt-out) or PLAN_OCR_AUTOFETCH=0. Pure, so it can be unit-tested.
export function shouldAutoFetchOcr(
  env: Record<string, string | undefined>,
  venvPythonExists: boolean,
  detModelExists: boolean,
): boolean {
  if (env.PLAN_OCR_HINTS === '0') return false; // PLAN_OCR_HINTS=0 turns OCR off
  if (env.VITEST) return false;
  if (env.PLAN_OCR_AUTOFETCH === '0') return false;
  return venvPythonExists && !detModelExists;
}

// The reason a failed `fetch_ocr.py` run gives for the warning: the last non-empty
// line of its stderr (the Python error), else the first line of err.message.
export function fetchFailureReason(err: unknown): string {
  const failure = (err ?? {}) as { stderr?: unknown; message?: unknown };
  let stderr = '';
  if (typeof failure.stderr === 'string') {
    stderr = failure.stderr;
  } else if (failure.stderr instanceof Uint8Array) {
    stderr = new TextDecoder('utf-8').decode(failure.stderr);
  }
  const stderrLines = stderr.split('\n').map((line) => line.trim()).filter(Boolean);
  if (stderrLines.length) return stderrLines[stderrLines.length - 1];
  const message = typeof failure.message === 'string' ? failure.message : '';
  const messageLine = message.split('\n').map((line) => line.trim()).find(Boolean);
  return messageLine ?? 'unknown error';
}
