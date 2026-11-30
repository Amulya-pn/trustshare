import { expect, test } from "@playwright/test";

const backend = "http://localhost:8000";
const workflows = [
  {
    name: "Trash restore",
    method: "POST",
    path: "/files/trash/77/restore",
  },
  {
    name: "Trash permanent delete",
    method: "DELETE",
    path: "/files/trash/77",
  },
  {
    name: "file version restore",
    method: "POST",
    path: "/files/77/versions/88/restore",
  },
];

for (const workflow of workflows) {
  test(`${workflow.name} sends folder unlock tokens only in the header`, async ({ page }) => {
    const requests = [];
    await page.addInitScript(() => {
      sessionStorage.setItem("trustshare_token", "playwright-session-token");
    });
    await page.route(`${backend}${workflow.path}`, async (route) => {
      const request = route.request();
      const body = request.postDataJSON() || {};
      const unlockToken = request.headers()["x-folder-unlock-token"] || null;
      requests.push({ method: request.method(), path: new URL(request.url()).pathname, body, unlockToken });

      const authorized = unlockToken === "cached-folder-unlock-token"
        && body.password === "file-password"
        && !Object.hasOwn(body, "folder_password");
      const realPassword = !unlockToken
        && body.password === "file-password"
        && body.folder_password === "actual-folder-password";
      if (!authorized && !realPassword) {
        return route.fulfill({ status: 403, json: { detail: "Folder authorization required." } });
      }
      if (workflow.method === "DELETE") return route.fulfill({ status: 204, body: "" });
      return route.fulfill({ json: { restored: true } });
    });

    await page.goto("/login");
    const outcomes = await page.evaluate(async (name) => {
      const api = await import("/src/api.js");
      const selected = {
        "Trash restore": api.restoreTrashedFile,
        "Trash permanent delete": api.permanentlyDeleteTrashedFile,
        "file version restore": api.restoreFileVersion,
      }[name];
      const invoke = (token, folderPassword) => name === "Trash restore"
        ? selected(77, "file-password", token, folderPassword)
        : name === "Trash permanent delete"
          ? selected(77, "file-password", token, folderPassword)
          : selected(77, 88, "file-password", token, folderPassword);
      const attempt = async (...args) => {
        try {
          await invoke(...args);
          return "success";
        } catch (error) {
          return error.response?.status || "error";
        }
      };
      return [
        await attempt("cached-folder-unlock-token", null),
        await attempt(null, null),
        await attempt(null, "actual-folder-password"),
      ];
    }, workflow.name);

    expect(outcomes).toEqual(["success", 403, "success"]);
    expect(requests).toEqual([
      {
        method: workflow.method,
        path: workflow.path,
        body: { password: "file-password" },
        unlockToken: "cached-folder-unlock-token",
      },
      {
        method: workflow.method,
        path: workflow.path,
        body: { password: "file-password" },
        unlockToken: null,
      },
      {
        method: workflow.method,
        path: workflow.path,
        body: { password: "file-password", folder_password: "actual-folder-password" },
        unlockToken: null,
      },
    ]);
  });
}
