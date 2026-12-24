import { afterEach, describe, expect, it, vi } from "vitest";
import { getHealth } from "../api";
import { MAX_RETRIES, retryDelay } from "../retry";

afterEach(() => vi.unstubAllGlobals());

async function failure(response: Response | Error): Promise<unknown> {
  vi.stubGlobal("fetch", async () => {
    if (response instanceof Error) throw response;
    return response;
  });
  return getHealth().then(() => null, (e) => e);
}

describe("retryDelay", () => {
  it("retries while the API is starting or down", async () => {
    for (const status of [500, 502, 503, 504]) {
      expect(retryDelay(await failure(new Response("", { status })), 0)).toBeGreaterThan(0);
    }
    expect(retryDelay(await failure(new TypeError("Failed to fetch")), 0)).toBeGreaterThan(0);
  });

  it("does not retry a request the API refused", async () => {
    const refused = new Response(JSON.stringify({ error: "area must be a number" }), { status: 400 });
    const error = await failure(refused);
    expect((error as Error).message).toBe("area must be a number");
    expect(retryDelay(error, 0)).toBeNull();
  });

  it("stops, and waits long enough for a one-minute model load", () => {
    const down = new TypeError("Failed to fetch");
    let total = 0;
    for (let i = 0; i < MAX_RETRIES; i++) total += retryDelay(down, i) as number;
    expect(total).toBeGreaterThan(90_000);
    expect(retryDelay(down, MAX_RETRIES)).toBeNull();
  });
});
