import { expect, type Page, test } from "@playwright/test";

type Scenario = "practice" | "denied" | "clock" | "renegotiate";
type Scenarios = Record<Scenario, () => Promise<Record<string, unknown>>>;

async function run(page: Page, scenario: Scenario): Promise<Record<string, unknown>> {
  await page.goto("/");
  await page.waitForSelector("body[data-ready=true]", { state: "attached" });
  return page.evaluate((name) => (window as unknown as { scenarios: Scenarios }).scenarios[name](), scenario);
}

test("practice echoes the microphone and answers typed prompts", async ({ page }) => {
  const result = await run(page, "practice");
  expect(result.remoteKinds).toEqual(["audio"]);
  const [feedback] = result.feedback as { text: string; audio_frames: number }[];
  expect(feedback?.text).toBe("You said: hello tutor");
  expect(feedback?.audio_frames).toBeGreaterThan(0);
  expect(result.inboundAudio).toBeGreaterThan(0);
  expect(result.reason).toBe("closed");
  expect(result.state).toBe("closed");
  expect(result.microphoneLive).toBe(true);
});

test("dependency admission denies a wrong token before negotiation", async ({ page }) => {
  expect(await run(page, "denied")).toEqual({ code: "connection_failed" });
});

test("server-offered sessions deliver video and typed ticks", async ({ page }) => {
  const result = await run(page, "clock");
  expect(result.ticks).toEqual([0, 1, 2]);
  expect(result.width).toBeGreaterThan(0);
  expect(result.state).toBe("closed");
  expect(result.measurement).toBe("presented");
  expect(result.reasons).toEqual(["first_frame", "stall_timeout", "recovered", "stopped"]);
  expect(result.stalledSessionOpen).toBe(true);
});

test("adding a track renegotiates an open session", async ({ page }) => {
  expect(await run(page, "renegotiate")).toEqual({ remote: 1, live: true });
});

test("manual redirects expose an opaque response in Chromium", async ({ page }) => {
  await page.goto("/");
  const result = await page.evaluate(async () => {
    const moduleUrl = "/static/sdk/dist/index.js";
    const { createClient } = await import(moduleUrl);
    const api = createClient({ baseUrl: location.origin });
    try {
      const response = await api.navigation.redirect();
      return { type: response.type, status: response.status, location: response.headers.get("Location") };
    } finally {
      await api.close();
    }
  });
  expect(result).toEqual({ type: "opaqueredirect", status: 0, location: null });
});

test("closing the application SDK closes its live WebRTC session", async ({ page }) => {
  await page.goto("/");
  const result = await page.evaluate(async () => {
    const moduleUrl = "/static/sdk/dist/index.js";
    const { createClient } = await import(moduleUrl);
    const credentials: string[] = [];
    const api = createClient({
      baseUrl: location.origin,
      auth: { async getCredentials({transport, url}: {transport: string; url: URL}) {
        credentials.push(transport + " " + url.protocol + url.pathname);
        return {query: {interval_ms: "100"}};
      }},
    });
    try {
      let received!: (value: number) => void;
      const firstTick = new Promise<number>(resolve => { received = resolve; });
      const session = await api.studio.clock.connect({}, {
        onMessage: { ticks: (tick: { sequence: number }) => received(tick.sequence) },
      });
      const tick = await firstTick;
      await api.close();
      return { credentials, tick, state: session.state, reason: (await session.closed).code };
    } finally {
      await api.close();
    }
  });
  expect(result).toEqual({ credentials: ["webrtc ws:/rtc/clock"], tick: 0, state: "closed", reason: "closed" });
});
