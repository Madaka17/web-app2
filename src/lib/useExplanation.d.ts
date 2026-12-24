// Types for useExplanation.js: the pure selector the TS tests call.
export interface ExplanationState {
  key: string | null;
  explanation: unknown;
  loading: boolean;
  error: unknown;
}
export declare function selectExplanationState(state: ExplanationState, key: string | null): ExplanationState;
