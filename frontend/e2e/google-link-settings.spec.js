import { expect, test } from "@playwright/test";

const backend = "http://localhost:8000";
const user = {
  id: 901,
  email: "normal-user@example.test",
  full_name: "Playwright User",
  role: "user",
  auth_provider: "local",
};
const preferences = {
  appearance: { theme: "dark", density: "comfortable", sidebar_collapsed: false },
  notifications: { in_app: { sharing: true, collaboration: true, expirations: true } },
  files: { view: "list", sort_by: "created_at", sort_direction: "desc", confirm_delete: true },
  accessibility: { reduce_motion: null, text_scale: 100, high_contrast: false },
};

async function openSettings(page, connectedProviders = []) {
  await page.addInitScript((currentUser) => {
    sessionStorage.setItem("trustshare_token", "playwright-user-token");
    sessionStorage.setItem("trustshare_user", JSON.stringify(currentUser));
  }, user);
  await page.route(`${backend}/**`, async (route) => {
    const { pathname } = new URL(route.request().url());
    if (pathname === "/auth/me") return route.fulfill({ json: user });
    if (pathname === "/account") {
      return route.fulfill({ json: {
        profile: { ...user, password_configured: true, status: "Active", created_at: null },
        preferences,
        connected_providers: connectedProviders,
      } });
    }
    if (pathname === "/files/storage") {
      return route.fulfill({ json: { used_bytes: 0, total_bytes: 1000, remaining_bytes: 1000, file_count: 0 } });
    }
    if (pathname === "/account/deletion-request") return route.fulfill({ json: { request: null } });
    if ([
      "/files",
      "/files/dashboard/favorites",
      "/files/dashboard/recent-uploads",
      "/files/dashboard/activity",
      "/files/shared/with-me",
      "/folders",
    ].includes(pathname)) return route.fulfill({ json: [] });
    if (pathname === "/files/dashboard/shares") return route.fulfill({ json: { summary: {}, invitations: [] } });
    return route.fulfill({ json: {} });
  });
  await page.goto("/dashboard/settings");
  await expect(page.getByRole("heading", { name: "Settings Center" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Profile & Account" })).toBeVisible();
}

test("Profile & Account exposes the secure Google link action and starts the continuation flow", async ({ page }) => {
  await openSettings(page);
  await expect(page.getByText("No external provider is connected.")).toBeVisible();

  const startRequest = page.waitForRequest((request) =>
    request.url() === `${backend}/auth/google/link/start` && request.method() === "POST",
  );
  await page.route(`${backend}/auth/google/link/start`, (route) => route.fulfill({
    json: {
      launch_ticket: "test-only-one-time-google-link-ticket-value",
      continuation_endpoint: "/auth/google/link/continue",
    },
  }));
  await page.route(`${backend}/auth/google/link/continue`, (route) => route.fulfill({
    status: 200,
    contentType: "text/html",
    body: "OAuth continuation reached.",
  }));
  const continuationRequest = page.waitForRequest((request) =>
    request.url().startsWith(`${backend}/auth/google/link/continue`),
  );

  await page.getByRole("button", { name: "Connect Google" }).click();
  await startRequest;
  const request = await continuationRequest;
  expect(request.method()).toBe("POST");
  expect(new URL(request.url()).search).toBe("");
  expect(request.postData()).toContain("launch_ticket=test-only-one-time-google-link-ticket-value");
});

test("linked Google status is visible without an extra link action", async ({ page }) => {
  await openSettings(page, ["google"]);
  await expect(page.locator(".settings-provider-list [role=status]")).toContainText("Google sign-in is connected");
  await expect(page.getByRole("button", { name: "Connect Google" })).toHaveCount(0);
});

test("Google link success refreshes provider status and shows confirmation", async ({ page }) => {
  await page.addInitScript((currentUser) => {
    sessionStorage.setItem("trustshare_token", "playwright-user-token");
    sessionStorage.setItem("trustshare_user", JSON.stringify(currentUser));
  }, user);
  await page.route(`${backend}/**`, async (route) => {
    const { pathname } = new URL(route.request().url());
    if (pathname === "/auth/me") return route.fulfill({ json: user });
    if (pathname === "/account") {
      return route.fulfill({ json: {
        profile: { ...user, password_configured: true, status: "Active", created_at: null },
        preferences,
        connected_providers: ["google"],
      } });
    }
    if (pathname === "/files/storage") return route.fulfill({ json: { used_bytes: 0, total_bytes: 1000, remaining_bytes: 1000, file_count: 0 } });
    if (pathname === "/account/deletion-request") return route.fulfill({ json: { request: null } });
    if ([
      "/files",
      "/files/dashboard/favorites",
      "/files/dashboard/recent-uploads",
      "/files/dashboard/activity",
      "/files/shared/with-me",
      "/folders",
    ].includes(pathname)) return route.fulfill({ json: [] });
    if (pathname === "/files/dashboard/shares") return route.fulfill({ json: { summary: {}, invitations: [] } });
    return route.fulfill({ json: {} });
  });
  await page.goto("/dashboard/settings?google_link=success");
  await expect(page.locator(".settings-success")).toContainText("Google was connected");
  await expect(page.locator(".settings-provider-list [role=status]")).toContainText("Google sign-in is connected");
  await expect(page.getByRole("button", { name: "Connect Google" })).toHaveCount(0);
  await expect(page).toHaveURL(/\/dashboard\/settings$/);
});

test("Google link cancellation and conflict messages are shown safely", async ({ page }) => {
  await openSettings(page);
  await page.goto("/dashboard/settings?google_link=cancelled");
  await expect(page.locator(".settings-success")).toContainText("was cancelled");
  await page.goto("/dashboard/settings?google_link=already_linked");
  await expect(page.getByRole("alert")).toContainText("already connected to another TrustShare account");
});
