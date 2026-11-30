import { expect, test } from "@playwright/test";

const backend = "http://localhost:8000";
const launchTicket = "test-only-one-time-google-link-ticket-value";

test("Google account linking submits its one-time ticket in a top-level POST body", async ({ page }) => {
  await page.route(`${backend}/auth/google/link/start`, (route) => route.fulfill({
    json: {
      launch_ticket: launchTicket,
      continuation_endpoint: "/auth/google/link/continue",
    },
    headers: { "Cache-Control": "no-store" },
  }));
  let continuationRequest;
  await page.route(`${backend}/auth/google/link/continue`, async (route) => {
    const request = route.request();
    continuationRequest = {
      method: request.method(),
      url: request.url(),
      body: request.postData(),
    };
    await route.fulfill({ status: 200, contentType: "text/html", body: "OAuth continuation reached." });
  });

  await page.goto("/login");
  const navigation = page.waitForRequest((request) => request.url().startsWith(`${backend}/auth/google/link/continue`));
  await page.evaluate(() => {
    void import("/src/api.js").then(({ startGoogleLink }) => startGoogleLink());
  });
  const request = await navigation;
  await expect.poll(() => continuationRequest).toBeTruthy();

  expect(request.method()).toBe("POST");
  expect(new URL(request.url()).pathname).toBe("/auth/google/link/continue");
  expect(new URL(request.url()).search).toBe("");
  expect(new URL(request.url()).hash).toBe("");
  expect(new URLSearchParams(request.postData()).get("launch_ticket")).toBe(launchTicket);
  expect(continuationRequest.method).toBe("POST");
  expect(continuationRequest.url).not.toContain(launchTicket);
  expect(continuationRequest.body).toContain(`launch_ticket=${encodeURIComponent(launchTicket)}`);
});
