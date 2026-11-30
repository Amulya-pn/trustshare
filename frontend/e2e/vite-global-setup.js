import { spawn, spawnSync } from "node:child_process";
import net from "node:net";
import path from "node:path";
import process from "node:process";
import { fileURLToPath } from "node:url";

function waitForExit(child, timeoutMs) {
  if (child.exitCode !== null || child.signalCode !== null) {
    return Promise.resolve(true);
  }

  return new Promise((resolve) => {
    const finish = (exited) => {
      clearTimeout(timer);
      child.removeListener("exit", onExit);
      resolve(exited);
    };
    const onExit = () => finish(true);
    const timer = setTimeout(() => finish(false), timeoutMs);
    child.once("exit", onExit);

    if (child.exitCode !== null || child.signalCode !== null) {
      finish(true);
    }
  });
}

function assertPortAvailable(host, port) {
  return new Promise((resolve, reject) => {
    const probe = net.createServer();
    probe.once("error", (error) => {
      if (error.code === "EADDRINUSE") {
        reject(new Error(`Playwright Vite port ${port} is already in use.`));
        return;
      }
      reject(error);
    });
    probe.listen(port, host, () => {
      probe.close((error) => (error ? reject(error) : resolve()));
    });
  });
}

async function stopVite(child) {
  if (child.exitCode !== null || child.signalCode !== null) return;

  child.kill();
  if (await waitForExit(child, 3000)) return;

  if (process.platform === "win32" && child.pid) {
    spawnSync("taskkill", ["/PID", String(child.pid), "/T", "/F"], {
      windowsHide: true,
      timeout: 5000,
      stdio: "ignore",
    });
  } else {
    child.kill("SIGKILL");
  }

  if (!(await waitForExit(child, 3000))) {
    throw new Error("The Playwright Vite server did not exit during teardown.");
  }
}

export default async function globalSetup() {
  const port = Number(process.env.PLAYWRIGHT_PORT || 5174);
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    throw new Error("PLAYWRIGHT_PORT must be an integer between 1 and 65535.");
  }

  const host = "127.0.0.1";
  const baseURL = `http://${host}:${port}`;
  await assertPortAvailable(host, port);

  const rootDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
  const viteEntry = path.join(rootDir, "node_modules", "vite", "bin", "vite.js");
  const child = spawn(
    process.execPath,
    [viteEntry, "--host", host, "--port", String(port), "--strictPort"],
    { cwd: rootDir, env: process.env, stdio: "ignore", windowsHide: true },
  );
  let exitSummary = "unknown";
  child.once("exit", (code, signal) => {
    exitSummary = `exit code ${code}; signal ${signal}`;
  });
  child.once("error", (error) => {
    exitSummary = `spawn error ${error.code || error.name}`;
  });

  try {
    const deadline = Date.now() + 30000;
    while (Date.now() < deadline) {
      if (child.exitCode !== null || child.signalCode !== null) {
        throw new Error(`The Playwright Vite server exited before becoming ready (${exitSummary}).`);
      }
      try {
        const response = await fetch(baseURL);
        if (response.ok) {
          await response.arrayBuffer();
          return () => stopVite(child);
        }
      } catch {
        // Vite is still starting; retry until the bounded startup deadline.
      }
      await new Promise((resolve) => setTimeout(resolve, 150));
    }
    throw new Error("The Playwright Vite server did not become ready within 30 seconds.");
  } catch (error) {
    await stopVite(child);
    throw error;
  }
}
