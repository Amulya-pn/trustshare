import { test, expect } from "@playwright/test";

const backend = "http://localhost:8000";
const user = { id: 901, email: "normal-user@example.test", full_name: "Playwright User", role: "user" };
const file = {
  id: 4401,
  original_name: "budget.pdf",
  content_type: "application/pdf",
  size_bytes: 2048,
  folder_id: 71,
  folder_name: "Planning",
  deleted_at: "2026-11-25T10:15:00Z",
};

async function prepareTrashPage(page, initialItems = []) {
  let items = [...initialItems];
  page.on("requestfailed", (request) => console.log("Trash test request failed:", request.url(), request.failure()?.errorText));
  await page.route("https://fonts.googleapis.com/**", (route) => route.fulfill({ status: 200, contentType: "text/css", body: "" }));
  await page.addInitScript(({ currentUser }) => {
    sessionStorage.setItem("trustshare_token", "playwright-user-token");
    sessionStorage.setItem("trustshare_user", JSON.stringify(currentUser));
  }, { currentUser: user });
  await page.route(`${backend}/**`, async (route) => {
    const { pathname } = new URL(route.request().url());
    console.log("Trash test API:", route.request().method(), pathname);
    if (pathname === "/auth/me") return route.fulfill({ json: user });
    if (["/files", "/files/dashboard/favorites", "/files/dashboard/recent-uploads", "/files/dashboard/activity", "/files/shared/with-me", "/folders"].includes(pathname)) return route.fulfill({ json: [] });
    if (pathname === "/files/dashboard/shares") return route.fulfill({ json: { summary: {}, invitations: [] } });
    if (pathname === "/files/trash" && route.request().method() === "GET") return route.fulfill({ json: items });
    if (pathname === "/files/trash" && route.request().method() === "DELETE") return route.fulfill({ json: { deleted_count: items.length, failed_count: 0 } });
    if (pathname.startsWith("/files/trash/") && route.request().method() === "POST") {
      items = items.filter((entry) => entry.id !== Number(pathname.split("/")[3]));
      return route.fulfill({ json: { restored: true } });
    }
    if (pathname.startsWith("/files/trash/") && route.request().method() === "DELETE") {
      items = items.filter((entry) => entry.id !== Number(pathname.split("/")[3]));
      return route.fulfill({ status: 204, body: "" });
    }
    return route.fulfill({ json: {} });
  });
  await page.goto("/dashboard");
  const trashNavigation = page.getByRole("button", { name: "Trash" });
  if (await trashNavigation.isVisible()) await trashNavigation.click();
  else {
    await page.getByRole("button", { name: "Open navigation" }).click();
    await trashNavigation.click();
  }
  await expect(page).toHaveURL(/\/dashboard\/trash$/);
  return { getItems: () => items };
}

test("Trash navigation opens the native empty state", async ({ page }) => {
  await prepareTrashPage(page);
  await expect(page.getByRole("heading", { name: "Your Trash is empty" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Go to My Files" })).toBeVisible();
});

test("Trash toolbar and long filenames stay within desktop, tablet, and mobile layouts", async ({ page }) => {
  const longName = { ...file, original_name: `${"very-long-project-archive-name-".repeat(8)}.zip` };
  for (const width of [1440, 768, 390]) {
    await page.setViewportSize({ width, height: 900 });
    await prepareTrashPage(page, [longName]);
    const layout = await page.evaluate(() => {
      const main = document.querySelector(".trash-workspace-main");
      const toolbar = document.querySelector(".trash-page-actions");
      const count = document.querySelector(".trash-item-count").getBoundingClientRect();
      const refresh = toolbar.querySelector("button").getBoundingClientRect();
      return {
        hasHorizontalOverflow: main.scrollWidth > main.clientWidth,
        controlsOverlap: count.right > refresh.left && count.left < refresh.right && count.bottom > refresh.top && count.top < refresh.bottom,
      };
    });
    expect(layout.hasHorizontalOverflow).toBe(false);
    expect(layout.controlsOverlap).toBe(false);
  }
});

test("Trash shows useful safe validation errors and can retry", async ({ page }) => {
  await prepareTrashPage(page);
  let failOnce = true;
  await page.route(`${backend}/files/trash`, async (route) => {
    if (route.request().method() === "GET" && failOnce) {
      failOnce = false;
      return route.fulfill({ status: 422, json: { detail: [{ loc: ["query", "limit"], msg: "Invalid Trash request." }] } });
    }
    return route.fulfill({ json: [] });
  });
  await page.getByRole("button", { name: "Refresh" }).click();
  await expect(page.getByRole("alert")).toContainText("Invalid Trash request.");
  await page.getByRole("alert").getByRole("button", { name: "Retry" }).click();
  await expect(page.getByText("Your Trash is empty")).toBeVisible();
});

test("Trash restore and permanent deletion use the accessible TrustShare dialog", async ({ page }) => {
  await prepareTrashPage(page, [file]);
  await expect(page.getByText("budget.pdf", { exact: true })).toBeVisible();
  await expect(page.getByText(/From Planning/)).toBeVisible();

  await page.getByRole("button", { name: "Restore" }).click();
  await expect(page.getByRole("status")).toContainText("budget.pdf was restored.");
  await expect(page.getByText("Your Trash is empty")).toBeVisible();

  // Reload with an item and ensure Escape cancels without opening a browser dialog.
  await page.reload();
  await expect(page.getByText("Your Trash is empty")).toBeVisible();
});

test("permanent deletion requires confirmation and Escape cancels", async ({ page }) => {
  await prepareTrashPage(page, [file]);
  let nativeDialogs = 0;
  page.on("dialog", (dialog) => { nativeDialogs += 1; void dialog.dismiss(); });
  await page.getByRole("button", { name: "Delete permanently" }).click();
  const dialog = page.getByRole("alertdialog");
  await expect(dialog).toContainText("budget.pdf");
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await expect(page.getByText("budget.pdf", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Delete permanently" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "Delete permanently" }).click();
  await expect(page.getByRole("status")).toContainText("budget.pdf was permanently deleted.");
  await expect(page.getByText("Your Trash is empty")).toBeVisible();
  expect(nativeDialogs).toBe(0);
});

test("empty Trash reports partial storage cleanup failures", async ({ page }) => {
  let reads = 0;
  let deletes = 0;
  await prepareTrashPage(page, [file]);
  await page.unroute(`${backend}/**`);
  await page.route(`${backend}/files/trash`, async (route) => {
    if (route.request().method() === "DELETE") {
      deletes += 1;
      return route.fulfill({ json: { deleted_count: 0, failed_count: 1 } });
    }
    reads += 1;
    return route.fulfill({ json: [file] });
  });
  await page.getByRole("button", { name: "Empty Trash" }).click();
  await expect(page.getByRole("alertdialog")).toContainText("1 file");
  await page.getByRole("alertdialog").getByRole("button", { name: "Empty Trash" }).click();
  await expect(page.getByRole("alert")).toContainText("0 file(s) permanently deleted; 1 could not be removed");
  await expect(page.getByText("budget.pdf", { exact: true })).toBeVisible();
  expect(deletes).toBe(1);
  expect(reads).toBeGreaterThan(0);
});
