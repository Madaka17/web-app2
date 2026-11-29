import { describe, expect, it } from 'vitest';
import { shouldAutoFetchOcr } from './ocr-autofetch';

describe('shouldAutoFetchOcr', () => {
  it('fetches when the ml venv exists and the OCR model is missing', () => {
    expect(shouldAutoFetchOcr({}, true, false)).toBe(true);
  });

  it('does nothing when the OCR model is already there', () => {
    expect(shouldAutoFetchOcr({}, true, true)).toBe(false);
  });

  it('does nothing without the ml venv python', () => {
    expect(shouldAutoFetchOcr({}, false, false)).toBe(false);
  });

  it('is skipped when PLAN_OCR_AUTOFETCH=0', () => {
    expect(shouldAutoFetchOcr({ PLAN_OCR_AUTOFETCH: '0' }, true, false)).toBe(false);
  });

  it('is skipped under vitest', () => {
    expect(shouldAutoFetchOcr({ VITEST: 'true' }, true, false)).toBe(false);
  });

  it('still fetches for other PLAN_OCR_AUTOFETCH values', () => {
    expect(shouldAutoFetchOcr({ PLAN_OCR_AUTOFETCH: '1' }, true, false)).toBe(true);
  });
});
