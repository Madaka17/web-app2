import { useCallback, useEffect, useState } from "react";
import { predict } from "./api";
import { retryDelay } from "./retry";

const DEBOUNCE_MS = 450;
// While the 3D pin is dragged; shorter than its pick interval (MapCanvas3D), so each pick gets its price.
const LIVE_DEBOUNCE_MS = 40;
const EMPTY = { result: null, resultPayload: null, running: false, error: null, down: false, retrying: false };

/**
 * Debounced price prediction for a request body. Any earlier request is aborted
 * when the body changes. A null body cancels the pending request and clears the
 * result. The previous result stays on screen while the next one loads.
 * `down` means the API did not answer; it is then retried (`retrying`) a limited
 * number of times, and `retry` starts over.
 */
export function usePrediction(payload, live = false) {
  const [state, setState] = useState(EMPTY);
  const [round, setRound] = useState(0);
  const retry = useCallback(() => setRound((n) => n + 1), []);
  // Keying on the serialised body means a new object with the same content does not refetch.
  const key = payload ? JSON.stringify(payload) : null;

  useEffect(() => {
    if (key === null) {
      setState(EMPTY);
      return undefined;
    }
    const body = JSON.parse(key);
    const controller = new AbortController();
    setState((s) => ({ ...s, running: true, error: null, down: false, retrying: false }));

    let timer;
    const run = (attempt) => {
      predict(body, controller.signal)
        .then((result) => {
          if (controller.signal.aborted) return;
          setState({ ...EMPTY, result, resultPayload: body });
        })
        .catch((err) => {
          if (controller.signal.aborted || err?.name === "AbortError") return;
          const delay = retryDelay(err, attempt);
          setState((s) => ({
            ...s, running: false, error: err?.message ?? String(err), down: retryDelay(err, 0) !== null, retrying: delay !== null,
          }));
          if (delay !== null) timer = setTimeout(() => run(attempt + 1), delay);
        });
    };
    timer = setTimeout(() => run(0), live ? LIVE_DEBOUNCE_MS : DEBOUNCE_MS);

    return () => {
      clearTimeout(timer);
      controller.abort();
    };
    // `live` only changes together with the target, and so with the key.
  }, [key, round]);

  return { ...state, retry };
}
