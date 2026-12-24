// Floor-plan reading for the /build-cost page: shrink the image in the browser,
// start a read job on the API (ml/plan_reader.py) and poll it. A read takes about
// 10 seconds; it stays a polled job so a slow read never hits the tunnel's 100 s limit.
import type { Plan, RoomType } from "./buildCost";

const BASE = import.meta.env.VITE_API_URL ?? "";
// Full-resolution upload for OCR. The AI copy is made on the server from this image.
const LONG_EDGE = 3200;
const FLOOR_EDGE = 1600;
const EDGE_STEP = 400;
// The API rejects images over 8 MB; keep a margin below that.
const SOFT_LIMIT_BYTES = 7.5 * 1024 * 1024;
const POLL_MS = 3000;
const GIVE_UP_MS = 240_000;

/** One floor whose size the OCR reader changed, in square metres. */
export interface FloorOverride {
  floor: number;
  ai_area: number;
  ocr_area: number;
  basis: "floor_size" | "rooms";
}

/** A floor the reader looked at but did not change. */
export interface FloorOverrideSkipped {
  floor?: number;
  skipped: string;
}

/** The dimension-line chains the AI was given (present only when OCR ran). */
export interface PlanDimsSource {
  x_segments: number[];
  y_segments: number[];
  x_total: number | null;
  y_total: number | null;
  labels_kept: number;
  labels_dropped: number;
}

/** How the read was produced. Optional: older APIs and cached reads omit it. */
export interface PlanSources {
  floor_sizes: "ocr" | "ai";
  ocr_lines: number;
  ocr: "ok" | "disabled" | "unavailable" | "error" | "timeout" | "busy";
  floor_override?: Array<FloorOverride | FloorOverrideSkipped>;
  /** The floor-plan box the AI read was cropped to (a page with several drawings). */
  crop?: { bbox: [number, number, number, number]; reason: string };
  dims?: PlanDimsSource;
}

export interface ReadPlan extends Plan {
  floors: number;
  /** Absent on answers cached or served before the scale check existed. */
  has_scale?: boolean;
  sources?: PlanSources;
}

/** The floor-size overrides that were applied (skipped entries removed). */
export function appliedOverrides(sources: PlanSources | null | undefined): FloorOverride[] {
  return (sources?.floor_override ?? []).filter(
    (e): e is FloorOverride =>
      !("skipped" in e) && Number.isFinite(e.ai_area) && Number.isFinite(e.ocr_area),
  );
}

/** Error code from the API, or "network". The page maps it to a message. */
export class PlanReadError extends Error {
  constructor(public code: string) {
    super(code);
  }
}

/** Scale that brings the long edge to at most longEdge; never enlarges. */
export function uploadScale(w: number, h: number, longEdge: number = LONG_EDGE): number {
  return Math.min(1, longEdge / Math.max(w, h));
}

/**
 * Encodings to try in order, stopping at the first under SOFT_LIMIT_BYTES: q0.85 at the
 * full edge, then q0.75 at the same edge, then q0.75 with the long edge reduced by
 * EDGE_STEP down to FLOOR_EDGE. An image smaller than the start edge is never enlarged.
 */
export function uploadAttempts(w: number, h: number): Array<{ edge: number; quality: number }> {
  const start = Math.min(LONG_EDGE, Math.max(w, h));
  const out = [{ edge: start, quality: 0.85 }, { edge: start, quality: 0.75 }];
  for (let edge = start - EDGE_STEP; edge >= FLOOR_EDGE; edge -= EDGE_STEP) {
    out.push({ edge, quality: 0.75 });
  }
  return out;
}

/** JPEG bytes for a base64 payload of the given length (without the data: prefix). */
function base64Bytes(b64: string): number {
  return Math.floor((b64.length * 3) / 4);
}

/** JPEG, white background, base64 without the data: prefix; see uploadAttempts. */
export async function downscale(file: File): Promise<{ image: string; mime: string }> {
  const bitmap = await createImageBitmap(file).catch(() => {
    throw new PlanReadError("bad_image");
  });
  const { width, height } = bitmap;
  let image = "";
  try {
    for (const { edge, quality } of uploadAttempts(width, height)) {
      const scale = uploadScale(width, height, edge);
      const canvas = document.createElement("canvas");
      canvas.width = Math.round(width * scale);
      canvas.height = Math.round(height * scale);
      const ctx = canvas.getContext("2d");
      if (!ctx) throw new PlanReadError("bad_image");
      // White under transparent PNG plans, which JPEG would otherwise turn black.
      ctx.fillStyle = "#fff";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      const url = canvas.toDataURL("image/jpeg", quality);
      image = url.slice(url.indexOf(",") + 1);
      if (base64Bytes(image) <= SOFT_LIMIT_BYTES) break;
    }
  } finally {
    bitmap.close();
  }
  return { image, mime: "image/jpeg" };
}

async function call(path: string, init: RequestInit): Promise<{ status: string; job_id?: string; result?: ReadPlan; code?: string }> {
  let res: Response;
  try {
    res = await fetch(`${BASE}${path}`, init);
  } catch (e) {
    if ((e as Error).name === "AbortError") throw e;
    throw new PlanReadError("network");
  }
  const body = await res.json().catch(() => ({ status: "error", code: "upstream" }));
  if (!res.ok || body.status === "error") throw new PlanReadError(body.code ?? "upstream");
  return body;
}

const ROOM_TYPES: RoomType[] = ["living", "bedroom", "kitchen", "bathroom", "other"];

/** Reads the plan; onTick gets the elapsed seconds while waiting. */
export async function readPlan(file: File, signal: AbortSignal, onTick: (seconds: number) => void): Promise<ReadPlan> {
  const payload = await downscale(file);
  const started = Date.now();
  let job = await call("/api/plan/read", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    signal,
  });
  while (job.status === "pending") {
    if (Date.now() - started > GIVE_UP_MS) throw new PlanReadError("timeout");
    await new Promise((resolve, reject) => {
      const t = setTimeout(resolve, POLL_MS);
      signal.addEventListener("abort", () => {
        clearTimeout(t);
        reject(new DOMException("aborted", "AbortError"));
      });
    });
    onTick(Math.round((Date.now() - started) / 1000));
    job = await call(`/api/plan/read/${job.job_id}`, { signal });
  }
  const r = job.result;
  if (!r) throw new PlanReadError("unreadable");
  // The API already clamps; keep the page safe from an older API too.
  return {
    ...r,
    rooms: r.rooms.map((room) => ({ ...room, type: ROOM_TYPES.includes(room.type) ? room.type : "other" })),
  };
}
