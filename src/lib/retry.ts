import { ApiError } from "./api";

/** With retryDelay's waits this covers about two minutes; the API needs about one to load its model. */
export const MAX_RETRIES = 12;

/** Milliseconds to wait before retry number `attempt` (from 0), or null when a retry cannot help or the retries are used up. */
export function retryDelay(error: unknown, attempt: number): number | null {
  if (error instanceof ApiError && error.status < 500) return null;
  if (attempt >= MAX_RETRIES) return null;
  return Math.min(15_000, 3000 * 1.5 ** attempt);
}
