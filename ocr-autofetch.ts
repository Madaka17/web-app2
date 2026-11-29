// Decides whether `npm run dev` should download the floor-plan OCR model
// (ml/fetch_ocr.py) before the model API starts. Pure, so it can be unit-tested.
export function shouldAutoFetchOcr(
  env: Record<string, string | undefined>,
  venvPythonExists: boolean,
  detModelExists: boolean,
): boolean {
  if (env.VITEST) return false;
  if (env.PLAN_OCR_AUTOFETCH === '0') return false;
  return venvPythonExists && !detModelExists;
}
