import { describe, expect, it } from 'vitest';
import { fetchFailureReason, shouldAutoFetchOcr } from './ocr-autofetch';

describe('shouldAutoFetchOcr', () => {
  it('fetches when PLAN_OCR_HINTS=1, the ml venv exists and the OCR model is missing', () => {
    expect(shouldAutoFetchOcr({ PLAN_OCR_HINTS: '1' }, true, false)).toBe(true);
  });

  it('does nothing when PLAN_OCR_HINTS is unset (OCR is off by default)', () => {
    expect(shouldAutoFetchOcr({}, true, false)).toBe(false);
  });

  it('does nothing when PLAN_OCR_HINTS is not exactly 1', () => {
    expect(shouldAutoFetchOcr({ PLAN_OCR_HINTS: '0' }, true, false)).toBe(false);
    expect(shouldAutoFetchOcr({ PLAN_OCR_HINTS: 'true' }, true, false)).toBe(false);
  });

  it('does nothing when the OCR model is already there', () => {
    expect(shouldAutoFetchOcr({ PLAN_OCR_HINTS: '1' }, true, true)).toBe(false);
  });

  it('does nothing without the ml venv python', () => {
    expect(shouldAutoFetchOcr({ PLAN_OCR_HINTS: '1' }, false, false)).toBe(false);
  });

  it('is skipped when PLAN_OCR_AUTOFETCH=0', () => {
    expect(shouldAutoFetchOcr({ PLAN_OCR_HINTS: '1', PLAN_OCR_AUTOFETCH: '0' }, true, false)).toBe(false);
  });

  it('is skipped under vitest', () => {
    expect(shouldAutoFetchOcr({ PLAN_OCR_HINTS: '1', VITEST: 'true' }, true, false)).toBe(false);
  });

  it('still fetches for other PLAN_OCR_AUTOFETCH values', () => {
    expect(shouldAutoFetchOcr({ PLAN_OCR_HINTS: '1', PLAN_OCR_AUTOFETCH: '1' }, true, false)).toBe(true);
  });
});

describe('fetchFailureReason', () => {
  it('uses the last non-empty line of stderr', () => {
    const err = Object.assign(new Error('Command failed'), {
      stderr: 'downloading...\nWARN retrying\n\nconnection refused\n\n',
    });
    expect(fetchFailureReason(err)).toBe('connection refused');
  });

  it('decodes a Buffer stderr', () => {
    const err = Object.assign(new Error('Command failed'), {
      stderr: Buffer.from('starting\nHTTP 503 from host\n', 'utf-8'),
    });
    expect(fetchFailureReason(err)).toBe('HTTP 503 from host');
  });

  it('falls back to the first line of err.message when stderr is empty', () => {
    const err = Object.assign(new Error('spawn python ENOENT\nmore detail'), { stderr: '' });
    expect(fetchFailureReason(err)).toBe('spawn python ENOENT');
  });

  it('falls back to err.message when there is no stderr', () => {
    expect(fetchFailureReason(new Error('timed out'))).toBe('timed out');
  });

  it('returns a fixed label when there is nothing to report', () => {
    expect(fetchFailureReason(new Error(''))).toBe('unknown error');
    expect(fetchFailureReason('not an error')).toBe('unknown error');
  });
});
